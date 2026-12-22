"""Tests for the PlanPresentation receipt + delivery-stamp gate:
state.py's PlanPresentation dataclass/round-trip, cli.py's `present-plan` /
`confirm-delivery` commands, gates.py's plan_presentation_blockers (receipt
side and delivery side), and the cmd_approve refusal that closes the
ask-less-bypass residual this stage exists to remove."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli, delivery, gates
from agentctl.delivery import DeliveryStamp
from agentctl.plan import grants_sha256, load_plan, plan_has_any_grants
from agentctl.render import render_plan_grants
from agentctl.state import (
    Node,
    PLAN_PRESENTATION_ESSENCE_CAP_BYTES,
    PLAN_PRESENTATION_RENDERING_CAP_BYTES,
    PlanPresentation,
    SCHEMA_VERSION,
    SessionState,
    SHOW_FULL_PLAN_MARKER,
)
from agentctl.store import FileStateStore
from conftest import venue_plan
from lib import hook_wiring

_DELIVERY_GATE_HOOK = Path(__file__).resolve().parent.parent / "hook-plan-delivery-gate.py"


def _load_delivery_gate_hook():
    """Load the hyphenated hook module by path — same recipe as
    test_plan_delivery_gate_hook.py's _load_module, reused rather than
    re-implemented."""
    spec = importlib.util.spec_from_file_location("hook_plan_delivery_gate", _DELIVERY_GATE_HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ns(**kw) -> Namespace:
    return Namespace(**kw)


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "1")


@pytest.fixture
def home_store(tmp_path, monkeypatch):
    """A store whose root agrees with lib.config_root.resolve_agentctl_state_file,
    needed for any test that exercises the DELIVERY-side half of
    plan_presentation_blockers (or cmd_confirm_delivery/cmd_present_plan's
    interaction with the sidecar) — see the class summary for why the plain
    `store` fixture's tmp_path root does not agree with config_root's
    resolution."""
    home = tmp_path / "home"
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return FileStateStore(home / "agentctl" / "state")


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
    # Unarmed whatever the machine's settings say: these tests are about the presentation.
    state.order_agreement_armed = False
    state.order_agreement_exemption = ""
    store.save(state)
    cli.cmd_plan(ns(session=sid), store=store)
    cli.cmd_submit_plan(ns(session=sid, plan=plan), store=store)


def _declared_venue_plan(fixtures_dir, tmp_path) -> str:
    """A copy of `plan_two_stage.toml` declaring `repo_root = tmp_path`: the
    bare fixture declares no venue, so its relative `output_artifacts` derive
    no grant, and a substantive session refuses it at submit."""
    return str(venue_plan(fixtures_dir / "plan_two_stage.toml", tmp_path / "declared-venue", tmp_path))


def _grants_blocks(plan_path=None) -> str:
    """Both the compact (essence-kind) and full (full-kind) grants renderings
    of plan_two_stage.toml (or of `plan_path`), so appending this once
    satisfies cmd_present_plan's completeness check regardless of which
    `kind` the caller presents."""
    doc = load_plan(plan_path or str(Path(__file__).resolve().parent / "fixtures" / "plan_two_stage.toml"))
    return (
        render_plan_grants(doc, fmt="compact").strip()
        + "\n\n"
        + render_plan_grants(doc, fmt="full").strip()
    )


def _write_rendering(tmp_path, text, name="rendering.txt", plan_path=None) -> str:
    p = tmp_path / name
    p.write_text(text + "\n\n" + _grants_blocks(plan_path), encoding="utf-8")
    return str(p)


def _sha256_file(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _present_essence(store, sid, rendering, *, max_rounds=3):
    """Present an essence the way the coordinator does under the pointer form:
    a rendering missing the pointer/floor lines is refused once with those lines
    handed back verbatim; pasting them into the rendering and re-running
    stamps. Returns the last Directive (ok or refusal)."""
    d = None
    for _ in range(max_rounds):
        d = cli.cmd_present_plan(
            ns(session=sid, kind="essence", rendering_file=rendering, emit_skeleton=False),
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


# --- state round trip ----------------------------------------------------------

def test_state_round_trip_plan_presentation():
    pp = PlanPresentation(
        plan_path="/plan.toml", kind="essence", plan_sha256="a" * 64,
        rendering_sha256="b" * 64, rendering_text="hello", presented_ts=123.0,
    )
    s = SessionState(session_id="s", task_id="t", plan_presentations=[pp])
    assert s.schema_version == SCHEMA_VERSION
    round_tripped = SessionState.from_dict(json.loads(json.dumps(s.to_dict())))
    assert round_tripped == s


def test_legacy_state_with_no_plan_presentations_key_loads_empty():
    raw = SessionState(session_id="s", task_id="t").to_dict()
    raw.pop("plan_presentations", None)
    s = SessionState.from_dict(raw)
    assert s.plan_presentations == []


def test_plan_presentation_requires_presented_ts():
    with pytest.raises(TypeError):
        PlanPresentation(
            plan_path="/plan.toml", kind="essence", plan_sha256="a",
            rendering_sha256="b", rendering_text="x",
        )


# --- cmd_present_plan: essence / full / skeleton / supersede / cap ------------

def test_present_plan_essence_stamps_receipt(store, fixtures_dir, tmp_path, gate_on):
    sid = "pp1"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    rendering = _write_rendering(tmp_path, "Summary of the plan.")

    d = _present_essence(store, sid, rendering)
    assert d.ok is True
    s = store.load(sid)
    assert len(s.plan_presentations) == 1
    p = s.plan_presentations[0]
    assert p.kind == "essence"
    assert p.plan_sha256 == _sha256_file(plan)
    assert p.rendering_sha256 == _sha256_file(rendering)
    assert p.presented_ts > 0

    # The essence directive must hand the coordinator the full choreography —
    # the marker literal and the three ordered steps — at the one point it is
    # guaranteed to read it, rather than leaving that to forgettable prose.
    assert SHOW_FULL_PLAN_MARKER in d.detail
    assert "sleep 2" in d.detail
    assert "FINAL text" in d.detail
    assert "next turn" in d.detail
    assert d.data["show_full_plan_marker"] == SHOW_FULL_PLAN_MARKER
    assert isinstance(d.data["next_steps"], list) and len(d.data["next_steps"]) == 3


def test_present_plan_full_directive_detail_unchanged(store, fixtures_dir, tmp_path, gate_on):
    """Regression guard: only the essence branch gained the choreography —
    the full-kind directive's detail text is byte-identical to before."""
    sid = "pp1f"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    rendering = _write_rendering(
        tmp_path, "[stage 1] Scaffold module\nbody1\n[stage 2] Add tests\nbody2\n"
    )

    d = cli.cmd_present_plan(
        ns(session=sid, kind="full", rendering_file=rendering, emit_skeleton=False),
        store=store,
    )
    assert d.ok is True
    assert d.detail == (
        "presentation receipt recorded (kind=full); emit this exact rendering "
        "as the turn's FINAL text message so the delivery hook can verify it "
        "actually reached the user"
    )
    assert set(d.data.keys()) == {
        "rendering_sha256", "plan_sha256", "writer_gate", "closing_arming", "next_steps",
    }


def test_emitted_essence_marker_satisfies_hook(store, fixtures_dir, tmp_path, gate_on):
    """Cross-component regression test for the exact fixable problem: the
    marker the ENGINE EMITS, dropped into an ask option, must actually clear
    the hook's own marker check — and an ask with no marker at all must still
    be denied with _NO_MARKER_REASON."""
    sid = "pp1x"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    rendering = _write_rendering(tmp_path, "Summary of the plan.")

    d = _present_essence(store, sid, rendering)
    assert d.ok is True
    marker = d.data["show_full_plan_marker"]

    hook = _load_delivery_gate_hook()
    tool_input_with_marker = {
        "questions": [{"options": [{"label": f"show the full plan {marker}"}]}]
    }
    assert hook._has_show_full_plan_option(tool_input_with_marker) is True

    decision, reason, _delivery_verified = hook.gate_decision(
        "PLAN_READY", 100.0, 90.0, turn_start_ts=110.0,
        presentation_active=True,
        receipt=PlanPresentation(
            plan_path=plan, kind="essence", plan_sha256="a" * 64,
            rendering_sha256="b" * 64, rendering_text="Summary of the plan.",
            presented_ts=100.0,
        ),
        receipt_stale_reason=None,
        delivered_texts=[("Summary of the plan.", 105.0)],
        has_show_full_plan_option=False,
        is_approval_ask=True,
    )
    assert decision == "deny"
    assert reason == hook._NO_MARKER_REASON


def test_present_plan_full_missing_stage_anchor_rejected_nothing_stamped(
    store, fixtures_dir, tmp_path, gate_on
):
    sid = "pp2"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    rendering = _write_rendering(tmp_path, "[stage 1] only one stage here\nbody")

    d = cli.cmd_present_plan(
        ns(session=sid, kind="full", rendering_file=rendering, emit_skeleton=False),
        store=store,
    )
    assert d.ok is False
    assert d.data.get("missing") == [2]
    assert store.load(sid).plan_presentations == []


def test_present_plan_full_complete_stamps(store, fixtures_dir, tmp_path, gate_on):
    sid = "pp3"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    rendering = _write_rendering(
        tmp_path, "[stage 1] Scaffold module\nbody1\n[stage 2] Add tests\nbody2\n"
    )

    d = cli.cmd_present_plan(
        ns(session=sid, kind="full", rendering_file=rendering, emit_skeleton=False),
        store=store,
    )
    assert d.ok is True
    assert [p.kind for p in store.load(sid).plan_presentations] == ["full"]


def test_emit_skeleton_enumerates_stages_in_order_and_stamps_nothing(
    store, fixtures_dir, gate_on
):
    sid = "sk1"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)

    d = cli.cmd_present_plan(
        ns(session=sid, emit_skeleton=True, kind="essence", rendering_file=None),
        store=store,
    )
    assert d.ok is True
    assert d.data["skeleton"] == "[stage 1] Scaffold module\n[stage 2] Add tests\n"
    assert d.data["stage_count"] == 2
    assert store.load(sid).plan_presentations == []


def test_present_plan_missing_rendering_file_non_ok_nothing_stamped(
    store, fixtures_dir, gate_on
):
    sid = "pp4"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)

    d = cli.cmd_present_plan(
        ns(session=sid, kind="essence", rendering_file="/no/such/file", emit_skeleton=False),
        store=store,
    )
    assert d.ok is False
    assert store.load(sid).plan_presentations == []


def test_supersede_essence_leaves_one_receipt_the_newest(store, fixtures_dir, tmp_path, gate_on):
    sid = "sup1"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    r1 = _write_rendering(tmp_path, "first", "r1.txt")
    r2 = _write_rendering(tmp_path, "second", "r2.txt")

    _present_essence(store, sid, r1)
    _present_essence(store, sid, r2)

    essence = [p for p in store.load(sid).plan_presentations if p.kind == "essence"]
    assert len(essence) == 1
    # the superseding receipt binds the FINAL r2 bytes (pointer lines pasted in)
    assert essence[0].rendering_text == Path(r2).read_text(encoding="utf-8")


def test_essence_and_full_presentations_leave_two_receipts(store, fixtures_dir, tmp_path, gate_on):
    sid = "sup2"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    r1 = _write_rendering(tmp_path, "essence text", "e.txt")
    r2 = _write_rendering(
        tmp_path, "[stage 1] Scaffold module\nb1\n[stage 2] Add tests\nb2\n", "f.txt"
    )

    _present_essence(store, sid, r1)
    cli.cmd_present_plan(ns(session=sid, kind="full", rendering_file=r2, emit_skeleton=False), store=store)

    assert sorted(p.kind for p in store.load(sid).plan_presentations) == ["essence", "full"]


# --- cmd_present_plan essence gated on plan_review_blockers -------------------

@pytest.fixture
def review_gate_on(monkeypatch):
    monkeypatch.setenv("AGENTCTL_PLAN_REVIEW", "1")


def test_present_plan_essence_refused_without_review_nothing_stamped(
    store, fixtures_dir, tmp_path, gate_on, review_gate_on
):
    sid = "prg1"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    rendering = _write_rendering(tmp_path, "Summary of the plan.")

    d = cli.cmd_present_plan(
        ns(session=sid, kind="essence", rendering_file=rendering, emit_skeleton=False),
        store=store,
    )
    assert d.ok is False
    assert d.data["blockers"] == gates.plan_review_blockers(store.load(sid), plan)
    assert store.load(sid).plan_presentations == []


def test_present_plan_essence_allowed_after_passing_review(
    store, fixtures_dir, tmp_path, gate_on, review_gate_on
):
    sid = "prg2"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    cli.cmd_plan_review(
        ns(session=sid, verdict="pass", reviewer="thinker", concerns=None, note="",
           target=None, plan_digest=_sha256_file(plan)),
        store=store,
    )
    rendering = _write_rendering(tmp_path, "Summary of the plan.")

    d = _present_essence(store, sid, rendering)
    assert d.ok is True
    assert [p.kind for p in store.load(sid).plan_presentations] == ["essence"]


def test_present_plan_full_not_gated_by_plan_review(
    store, fixtures_dir, tmp_path, gate_on, review_gate_on
):
    sid = "prg3"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    rendering = _write_rendering(
        tmp_path, "[stage 1] Scaffold module\nbody1\n[stage 2] Add tests\nbody2\n"
    )

    d = cli.cmd_present_plan(
        ns(session=sid, kind="full", rendering_file=rendering, emit_skeleton=False),
        store=store,
    )
    assert d.ok is True
    assert [p.kind for p in store.load(sid).plan_presentations] == ["full"]


def test_present_plan_over_cap_rejected_not_truncated(store, fixtures_dir, tmp_path, gate_on):
    """Stage-4 re-base: the caps are per-kind, so an oversized ESSENCE must
    clear the measured essence cap to be refused for size, and the refusal
    names THAT cap — the full-kind 64 KiB cap is separately pinned by
    test_presentation_caps.test_full_rendering_in_band_refused_while_pointer_
    essence_passes."""
    sid = "cap1"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(store, sid, plan)
    rendering = _write_rendering(tmp_path, "x" * (PLAN_PRESENTATION_ESSENCE_CAP_BYTES + 1))

    d = cli.cmd_present_plan(
        ns(session=sid, kind="essence", rendering_file=rendering, emit_skeleton=False),
        store=store,
    )
    assert d.ok is False
    assert str(PLAN_PRESENTATION_ESSENCE_CAP_BYTES) in d.detail
    assert store.load(sid).plan_presentations == []


def test_present_plan_essence_missing_grants_block_rejected_nothing_stamped(
    store, fixtures_dir, tmp_path, gate_on
):
    """`plan_two_stage.toml` derives a grant on both stages (DR-O from each
    stage's `output_artifacts`), so `plan_has_any_grants` is True and the plan
    composes a grants manifest: an essence written without the pointer lines
    (unlike every other test in this file, which goes through
    `_present_essence`'s paste-and-retry loop) is refused and stamps nothing.
    Subject updated in place for the pointer form: the refusal names the
    manifest pointer/floor lines, not the inline grants block."""
    sid = "pp5"
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, sid, plan)
    rendering = tmp_path / "rendering.txt"
    rendering.write_text("Summary of the plan.\n", encoding="utf-8")

    d = cli.cmd_present_plan(
        ns(session=sid, kind="essence", rendering_file=str(rendering), emit_skeleton=False),
        store=store,
    )
    assert d.ok is False
    assert "pointer lines" in d.detail
    assert d.data["pointer_lines"] and d.data["floor_lines"]
    assert store.load(sid).plan_presentations == []


# --- receipt-side blockers (unit level) ----------------------------------------

def _subst(**kw) -> SessionState:
    kw.setdefault("plan_path", "/plan.toml")
    return SessionState(
        session_id="s", task_id="t", weight_class="SUBSTANTIVE",
        plan_verified=True, **kw
    )


def test_no_receipt_blocks(gate_on):
    blockers = gates.plan_presentation_blockers(_subst(), "/plan.toml")
    assert blockers and "no plan presentation recorded" in blockers[0]


def test_receipt_for_different_plan_path_blocks_as_stale(gate_on):
    pp = PlanPresentation(
        plan_path="/OTHER.toml", kind="essence", plan_sha256="", rendering_sha256="",
        rendering_text="", presented_ts=1.0,
    )
    blockers = gates.plan_presentation_blockers(_subst(plan_presentations=[pp]), "/plan.toml")
    assert blockers and "stale" in blockers[0]


def test_full_only_receipt_without_essence_blocks(gate_on):
    pp = PlanPresentation(
        plan_path="/plan.toml", kind="full", plan_sha256="", rendering_sha256="",
        rendering_text="", presented_ts=1.0,
    )
    blockers = gates.plan_presentation_blockers(_subst(plan_presentations=[pp]), "/plan.toml")
    assert blockers and "no plan presentation recorded" in blockers[0]


def test_inactive_session_clears(monkeypatch):
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "0")
    s = SessionState(session_id="s", task_id="t", weight_class="SMALL_CHANGE", plan_path="/plan.toml")
    assert gates.plan_presentation_blockers(s, "/plan.toml") == []


def test_env_zero_clears_even_for_substantive_session(monkeypatch):
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "0")
    assert gates.plan_presentation_blockers(_subst(), "/plan.toml") == []


def test_content_hash_mismatch_after_inplace_rewrite_blocks_as_stale(gate_on, tmp_path):
    plan = tmp_path / "plan.toml"
    plan.write_text("index = 1\n")
    pp = PlanPresentation(
        plan_path=str(plan), kind="essence", plan_sha256=_sha256_file(plan),
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
    )
    s = _subst(plan_path=str(plan), plan_presentations=[pp])
    plan.write_text("index = 2\n")  # in-place rewrite after presentation
    blockers = gates.plan_presentation_blockers(s, str(plan))
    assert blockers and "changed since it was presented" in blockers[0]


def test_content_hash_unreadable_target_degrades_to_path_binding_not_a_wedge(gate_on, tmp_path):
    missing = tmp_path / "gone.toml"
    pp = PlanPresentation(
        plan_path=str(missing), kind="essence", plan_sha256="deadbeef",
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
    )
    s = _subst(plan_path=str(missing), plan_presentations=[pp])
    blockers = gates.plan_presentation_blockers(s, str(missing))
    # receipt-side clears (degrades to path-only binding, per doubt-your-own
    # -snapshot fail-open discipline); falls through to the delivery check,
    # which blocks for its own, separate reason (no stamp exists at all).
    assert blockers and "delivery proof" in blockers[0]


def test_content_hash_empty_stored_hash_is_path_only(gate_on, tmp_path):
    plan = tmp_path / "plan.toml"
    plan.write_text("x")
    pp = PlanPresentation(
        plan_path=str(plan), kind="essence", plan_sha256="",
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
    )
    s = _subst(plan_path=str(plan), plan_presentations=[pp])
    blockers = gates.plan_presentation_blockers(s, str(plan))
    assert blockers and "delivery proof" in blockers[0]


# --- grants_approval_blockers (S3: approve refusing a stale grants_sha256) ----

def test_grants_approval_blockers_stale_digest_blocks(fixtures_dir, tmp_path, gate_on):
    """`plan_two_stage.toml` derives a grant on both stages (DR-O), so a
    receipt whose bound `grants_sha256` no longer matches the plan's current
    effective grant set must refuse `approve` — the materialization-layer
    (or out-of-band plan edit) drift `grants_approval_blockers` exists to
    catch, distinct from `plan_presentation_blockers`' own staleness check."""
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    doc = load_plan(plan)
    assert plan_has_any_grants(doc)
    pp = PlanPresentation(
        plan_path=plan, kind="essence", plan_sha256=_sha256_file(plan),
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
        grants_sha256="stale-digest-does-not-match",
    )
    blockers = gates.grants_approval_blockers(_subst(plan_presentations=[pp]), plan)
    assert blockers and "grant set changed" in blockers[0]


def test_grants_approval_blockers_missing_digest_blocks_fail_closed(fixtures_dir, tmp_path, gate_on):
    """A pre-schema-36 receipt has no `grants_sha256` at all (`None`) --
    treated as "never bound", not "matches", per the field's fail-closed
    docstring."""
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    pp = PlanPresentation(
        plan_path=plan, kind="essence", plan_sha256=_sha256_file(plan),
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
    )
    assert pp.grants_sha256 is None
    blockers = gates.grants_approval_blockers(_subst(plan_presentations=[pp]), plan)
    assert blockers and "grant set changed" in blockers[0]


_DR_P_ONLY_PLAN = """[meta]
repo_root = "{venue}"
weight_class = "small_change"
task_id = "t"
goal = "g"
done_criterion = "d"
criterion_type = "acceptance-review"
branch = "feat-a"

[[stage]]
index = 1
title = "S"
executor = "spawn:developer"
expected_result_image = "e"
criterion_type = "acceptance-review"
done_criterion = "d"
depends_on = []
"""


def test_a_plan_whose_only_grant_is_the_own_branch_push_is_bound_like_any_grant(
        tmp_path, gate_on):
    """DR-P derives no rule and no add_dir, so the grants-present predicate must count its
    commit/push resources too -- otherwise present-plan skips the grants block and approve
    skips the receipt digest check for a plan that grants a push."""
    from test_grants_own_branch import _git_repo

    _git_repo(tmp_path)
    plan = tmp_path / "plan.toml"
    plan.write_text(_DR_P_ONLY_PLAN.format(venue=tmp_path))
    doc = load_plan(str(plan), strict=True)
    assert plan_has_any_grants(doc)
    assert "push origin:feat-a" in render_plan_grants(doc, fmt="compact")
    pp = PlanPresentation(
        plan_path=str(plan), kind="essence", plan_sha256=_sha256_file(str(plan)),
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
        grants_sha256="stale-digest-does-not-match",
    )
    blockers = gates.grants_approval_blockers(_subst(plan_presentations=[pp]), str(plan))
    assert blockers and "grant set changed" in blockers[0]
    pp.grants_sha256 = grants_sha256(doc)
    assert gates.grants_approval_blockers(_subst(plan_presentations=[pp]), str(plan)) == []


def test_grants_approval_blockers_matching_digest_passes(fixtures_dir, gate_on):
    plan = str(fixtures_dir / "plan_two_stage.toml")
    doc = load_plan(plan)
    pp = PlanPresentation(
        plan_path=plan, kind="essence", plan_sha256=_sha256_file(plan),
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
        grants_sha256=grants_sha256(doc),
    )
    assert gates.grants_approval_blockers(_subst(plan_presentations=[pp]), plan) == []


def test_grants_approval_blockers_passes_across_pure_retitle(fixtures_dir, gate_on):
    # A stage retitle is a cosmetic refinement (CLAUDE.md's "Substantive plan
    # changes" refinement carve-out) -- it must not perturb the stage's derived
    # grant set, so a grants_sha256 stamped against the ORIGINAL title still
    # matches after the plan file is swapped for the retitled fixture (the two
    # fixtures differ ONLY in stage 1's title, confirmed by diff).
    original = str(fixtures_dir / "plan_two_stage_substantive.toml")
    retitled = str(fixtures_dir / "plan_two_stage_substantive_stage1_retitled.toml")
    original_doc = load_plan(original)
    retitled_doc = load_plan(retitled)
    assert grants_sha256(original_doc) == grants_sha256(retitled_doc)

    pp = PlanPresentation(
        plan_path=retitled, kind="essence", plan_sha256=_sha256_file(retitled),
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
        grants_sha256=grants_sha256(original_doc),
    )
    assert gates.grants_approval_blockers(_subst(plan_path=retitled, plan_presentations=[pp]), retitled) == []


def test_grants_approval_blockers_fails_open_when_plan_grants_nothing(tmp_path, gate_on):
    plan = tmp_path / "plan.toml"
    plan.write_text(
        "[meta]\n"
        "weight_class = \"small_change\"\n"
        "task_id = \"no-grants-demo\"\n"
        "goal = \"g\"\n"
        "done_criterion = \"d\"\n"
        "criterion_type = \"measurable\"\n"
        "\n"
        "[[stage]]\n"
        "index = 1\n"
        "title = \"Look something up\"\n"
        "executor = \"in_thread\"\n"
        "expected_result_image = \"result\"\n"
        "criterion_type = \"measurable\"\n"
        "done_criterion = \"done\"\n"
    )
    doc = load_plan(str(plan))
    assert not plan_has_any_grants(doc)
    pp = PlanPresentation(
        plan_path=str(plan), kind="essence", plan_sha256=_sha256_file(plan),
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
    )
    s = _subst(plan_path=str(plan), plan_presentations=[pp])
    # No grants_sha256 bound and none needed -- a comparison is meaningless
    # against a plan that grants nothing, so this fails open ([]).
    assert gates.grants_approval_blockers(s, str(plan)) == []


def test_grants_approval_blockers_fails_open_on_unparseable_plan(tmp_path, gate_on):
    plan = tmp_path / "plan.toml"
    plan.write_text("not a valid plan\n")
    pp = PlanPresentation(
        plan_path=str(plan), kind="essence", plan_sha256=_sha256_file(plan),
        rendering_sha256="r", rendering_text="t", presented_ts=1.0,
    )
    s = _subst(plan_path=str(plan), plan_presentations=[pp])
    # load_plan raises on this content -> fails open ([]), trusting
    # plan_presentation_blockers/plan_review_blockers to name the real problem.
    assert gates.grants_approval_blockers(s, str(plan)) == []


# --- delivery-side blockers (unit level, real sidecar via home_store) ---------

def _bound_state(store, sid, plan) -> tuple[SessionState, PlanPresentation]:
    plan.write_text("index = 1\n")
    receipt = PlanPresentation(
        plan_path=str(plan), kind="essence", plan_sha256=_sha256_file(plan),
        rendering_sha256="rend-sha", rendering_text="t", presented_ts=1.0,
    )
    s = SessionState(
        session_id=sid, task_id="t", weight_class="SUBSTANTIVE",
        plan_path=str(plan), plan_verified=True, plan_presentations=[receipt],
    )
    store.save(s)
    return s, receipt


def _probe(status, root="/probed/root", *, project_scope_covered=False):
    """A wiring-probe double. Injected rather than ambient: without the seam
    these assertions would consult whatever config root the test machine runs
    under and mean different things on different machines.

    ``project_scope_covered`` is the probe's record of whether it reached the
    project-level settings member; the absence sentence quotes it, so a double
    that could not vary it could not tell a derived sentence from a constant."""
    def probe(_basename):
        return hook_wiring.Wiring(
            basename=_basename, root=Path(root), status=status,
            project_scope_covered=project_scope_covered)
    return probe


def _explode(_basename):
    raise RuntimeError("settings are odd on this machine")


def test_delivery_missing_stamp_blocks(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, _ = _bound_state(home_store, "d1", plan)
    blockers = gates.plan_presentation_blockers(
        s, str(plan), probe=_probe(hook_wiring.WIRED))
    assert blockers and "no delivery proof recorded" in blockers[0]
    assert "confirm-delivery" in blockers[0]


# --- the no-stamp refusal diagnoses itself (message only, never the verdict) --

# Today's wording, pinned as a literal rather than read from gates: the point of
# these tests is that the three non-ABSENT answers leave it untouched, and an
# assertion against the constant the code returns could not detect a rewrite.
_GENERIC_NO_STAMP = (
    "no delivery proof recorded — the plan was presented but nothing "
    "confirms it reached the user; either let the delivery hook verify "
    "the turn's transcript, or run confirm-delivery --by <you> "
    "--note <why> --escape-reason <hook_not_installed|hook_not_fired|"
    "transcript_unverifiable|delivered_out_of_band|other> as the escape"
)


def test_no_stamp_absent_hook_names_hook_root_and_both_remedies(
        gate_on, home_store, tmp_path):
    """The whole point of the stage: when the producer of the proof is provably
    not wired into the root this session loads from, say so — and offer the two
    remedies that actually exist, not the one that cannot work."""
    plan = tmp_path / "plan.toml"
    s, _ = _bound_state(home_store, "d1a", plan)
    blockers = gates.plan_presentation_blockers(
        s, str(plan), probe=_probe(hook_wiring.ABSENT, root="/probed/root"))
    assert len(blockers) == 1
    msg = blockers[0]
    assert msg.startswith("no delivery proof recorded — ")
    assert gates.DELIVERY_HOOK_BASENAME in msg
    assert "/probed/root" in msg
    # Scoped, never a bare "not registered" — same discipline as hook_wiring,
    # and the scope is the one the probe reached rather than a constant: a
    # probe that also read the project member says a wider sentence here.
    assert "any user-level settings member" in msg
    wider = gates.plan_presentation_blockers(
        s, str(plan),
        probe=_probe(hook_wiring.ABSENT, project_scope_covered=True))
    assert "project-level included" in wider[0]
    # Both remedies, and NOT the unreachable one.
    assert "claude-task" in msg and "claude-agent" in msg
    assert "confirm-delivery --by <you> --note <why> --escape-reason " \
           + delivery.ESCAPE_HOOK_NOT_INSTALLED in msg
    assert "let the delivery hook verify" not in msg


def test_no_stamp_wired_hook_keeps_todays_wording(gate_on, home_store, tmp_path):
    """A wired hook that simply has not stamped yet: the generic refusal is the
    honest one, and it must survive byte-for-byte."""
    plan = tmp_path / "plan.toml"
    s, _ = _bound_state(home_store, "d1b", plan)
    blockers = gates.plan_presentation_blockers(
        s, str(plan), probe=_probe(hook_wiring.WIRED))
    assert blockers == [_GENERIC_NO_STAMP]


def test_no_stamp_unknown_wiring_keeps_todays_wording(gate_on, home_store, tmp_path):
    """UNKNOWN is not evidence of absence. Emitting the diagnosis here would be
    a confident causal claim from evidence that does not support it."""
    plan = tmp_path / "plan.toml"
    s, _ = _bound_state(home_store, "d1c", plan)
    blockers = gates.plan_presentation_blockers(
        s, str(plan), probe=_probe(hook_wiring.UNKNOWN))
    assert blockers == [_GENERIC_NO_STAMP]


def test_no_stamp_probe_failure_degrades_to_todays_wording(
        gate_on, home_store, tmp_path):
    """A gate that raised because a settings file is odd would be a worse
    failure than the message it was improving."""
    plan = tmp_path / "plan.toml"
    s, _ = _bound_state(home_store, "d1d", plan)
    blockers = gates.plan_presentation_blockers(s, str(plan), probe=_explode)
    assert blockers == [_GENERIC_NO_STAMP]


def test_no_stamp_verdict_is_identical_across_every_probe_answer(
        gate_on, home_store, tmp_path):
    """FAIL-CLOSED IS PRESERVED. The diagnosis changes what the gate SAYS and
    nothing else — a missing hook must never become a reason to let approval
    through."""
    plan = tmp_path / "plan.toml"
    s, _ = _bound_state(home_store, "d1e", plan)
    probes = [
        _probe(hook_wiring.ABSENT), _probe(hook_wiring.WIRED),
        _probe(hook_wiring.UNKNOWN), _explode,
    ]
    results = [gates.plan_presentation_blockers(s, str(plan), probe=p) for p in probes]
    assert all(len(r) == 1 for r in results), results
    # The lead phrase is a pinned interface now, not incidental prose: the
    # diagnosis is appended to it, never substituted for it.
    assert all(r[0].startswith("no delivery proof recorded — ") for r in results)
    # Exactly one message differs, and it is the ABSENT one.
    assert results[1] == results[2] == results[3] == [_GENERIC_NO_STAMP]
    assert results[0] != results[1]


def test_probe_is_not_consulted_when_a_valid_stamp_exists(
        gate_on, home_store, tmp_path):
    """Off the hot path by construction: a passing approval must not pay for a
    settings-chain read. The double fails the test if it is ever called."""
    plan = tmp_path / "plan.toml"
    s, receipt = _bound_state(home_store, "d1f", plan)
    stamp = DeliveryStamp(
        plan_path=receipt.plan_path, plan_sha256=receipt.plan_sha256,
        rendering_sha256=receipt.rendering_sha256, verified_ts=2.0,
        source=delivery.SOURCE_HOOK,
    )
    delivery.write_stamp(home_store.path("d1f"), stamp)

    def probe(_basename):
        raise AssertionError("the wiring probe was consulted on the passing path")

    assert gates.plan_presentation_blockers(s, str(plan), probe=probe) == []


def test_delivery_hook_stamp_matching_clears(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, receipt = _bound_state(home_store, "d2", plan)
    state_file = home_store.path("d2")
    stamp = DeliveryStamp(
        plan_path=receipt.plan_path, plan_sha256=receipt.plan_sha256,
        rendering_sha256=receipt.rendering_sha256, verified_ts=2.0, source=delivery.SOURCE_HOOK,
    )
    delivery.write_stamp(state_file, stamp)
    assert gates.plan_presentation_blockers(s, str(plan)) == []


def test_delivery_stale_plan_sha_blocks(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, receipt = _bound_state(home_store, "d3", plan)
    state_file = home_store.path("d3")
    stamp = DeliveryStamp(
        plan_path=receipt.plan_path, plan_sha256="stale" * 16,
        rendering_sha256=receipt.rendering_sha256, verified_ts=2.0, source=delivery.SOURCE_HOOK,
    )
    delivery.write_stamp(state_file, stamp)
    blockers = gates.plan_presentation_blockers(s, str(plan))
    assert blockers and "delivery proof is stale" in blockers[0]


def test_delivery_mismatched_rendering_sha_blocks(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, receipt = _bound_state(home_store, "d4", plan)
    state_file = home_store.path("d4")
    stamp = DeliveryStamp(
        plan_path=receipt.plan_path, plan_sha256=receipt.plan_sha256,
        rendering_sha256="other-rendering-superseded", verified_ts=2.0, source=delivery.SOURCE_HOOK,
    )
    delivery.write_stamp(state_file, stamp)
    blockers = gates.plan_presentation_blockers(s, str(plan))
    assert blockers and "delivery proof is stale" in blockers[0]


def test_delivery_corrupt_sidecar_blocks_not_fail_open(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, _ = _bound_state(home_store, "d5", plan)
    state_file = home_store.path("d5")
    sidecar = delivery.stamp_path_for(state_file)
    sidecar.write_text("{not valid json", encoding="utf-8")
    blockers = gates.plan_presentation_blockers(
        s, str(plan), probe=_probe(hook_wiring.WIRED))
    assert blockers and "no delivery proof recorded" in blockers[0]


def test_delivery_override_with_by_and_note_clears(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, receipt = _bound_state(home_store, "d6", plan)
    state_file = home_store.path("d6")
    stamp = DeliveryStamp(
        plan_path=receipt.plan_path, plan_sha256=receipt.plan_sha256,
        rendering_sha256=receipt.rendering_sha256, verified_ts=2.0,
        source=delivery.SOURCE_OVERRIDE, by="fedor", note="hook not installed",
    )
    delivery.write_stamp(state_file, stamp)
    assert gates.plan_presentation_blockers(s, str(plan)) == []


def test_delivery_override_missing_note_blocks(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, receipt = _bound_state(home_store, "d7", plan)
    state_file = home_store.path("d7")
    stamp = DeliveryStamp(
        plan_path=receipt.plan_path, plan_sha256=receipt.plan_sha256,
        rendering_sha256=receipt.rendering_sha256, verified_ts=2.0,
        source=delivery.SOURCE_OVERRIDE, by="fedor", note="",
    )
    delivery.write_stamp(state_file, stamp)
    blockers = gates.plan_presentation_blockers(s, str(plan))
    assert blockers and "requires a non-empty" in blockers[0] and "note" in blockers[0]


def test_delivery_override_missing_by_blocks(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, receipt = _bound_state(home_store, "d8", plan)
    state_file = home_store.path("d8")
    stamp = DeliveryStamp(
        plan_path=receipt.plan_path, plan_sha256=receipt.plan_sha256,
        rendering_sha256=receipt.rendering_sha256, verified_ts=2.0,
        source=delivery.SOURCE_OVERRIDE, by="", note="hook not installed",
    )
    delivery.write_stamp(state_file, stamp)
    blockers = gates.plan_presentation_blockers(s, str(plan))
    assert blockers and "requires a non-empty" in blockers[0] and "by" in blockers[0]


def test_delivery_unknown_source_blocks(gate_on, home_store, tmp_path):
    plan = tmp_path / "plan.toml"
    s, receipt = _bound_state(home_store, "d9", plan)
    state_file = home_store.path("d9")
    stamp = DeliveryStamp(
        plan_path=receipt.plan_path, plan_sha256=receipt.plan_sha256,
        rendering_sha256=receipt.rendering_sha256, verified_ts=2.0, source="carrier-pigeon",
    )
    delivery.write_stamp(state_file, stamp)
    blockers = gates.plan_presentation_blockers(s, str(plan))
    assert blockers and "delivery stamp source is" in blockers[0]


# --- cmd_confirm_delivery -------------------------------------------------------

def test_confirm_delivery_rejects_by_hook_case_insensitively(home_store, fixtures_dir, tmp_path, gate_on):
    sid = "cd1"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(home_store, sid, plan)
    rendering = _write_rendering(tmp_path, "essence text")
    cli.cmd_present_plan(
        ns(session=sid, kind="essence", rendering_file=rendering, emit_skeleton=False),
        store=home_store,
    )
    d = cli.cmd_confirm_delivery(ns(session=sid, by="HOOK", note="x", escape_reason=delivery.ESCAPE_HOOK_NOT_FIRED), store=home_store)
    assert d.ok is False


def test_confirm_delivery_requires_essence_receipt_first(home_store, fixtures_dir, gate_on):
    sid = "cd2"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(home_store, sid, plan)
    d = cli.cmd_confirm_delivery(ns(session=sid, by="fedor", note="x", escape_reason=delivery.ESCAPE_HOOK_NOT_FIRED), store=home_store)
    assert d.ok is False


def test_confirm_delivery_missing_note_refuses(home_store, fixtures_dir, tmp_path, gate_on):
    sid = "cd3"
    plan = str(fixtures_dir / "plan_two_stage.toml")
    _to_plan_ready(home_store, sid, plan)
    rendering = _write_rendering(tmp_path, "essence text")
    cli.cmd_present_plan(
        ns(session=sid, kind="essence", rendering_file=rendering, emit_skeleton=False),
        store=home_store,
    )
    d = cli.cmd_confirm_delivery(ns(session=sid, by="fedor", note="", escape_reason=delivery.ESCAPE_HOOK_NOT_FIRED), store=home_store)
    assert d.ok is False


# --- cmd_approve integration: the ask-less-bypass fence ------------------------

def test_approve_blocked_without_essence_presentation(home_store, fixtures_dir, tmp_path, gate_on):
    sid = "apr1"
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(home_store, sid, plan)
    cli.cmd_plan_review(
        ns(session=sid, verdict="pass", reviewer="thinker", concerns=None, note="",
           target=None, plan_digest=_sha256_file(plan)),
        store=home_store,
    )
    d = cli.cmd_approve(ns(session=sid, by="user"), store=home_store)
    assert d.ok is False
    assert d.node == Node.PLAN_READY.value
    assert any("presentation" in b or "present-plan" in b for b in d.data["blockers"])


def test_approve_proceeds_with_receipt_and_matching_delivery_stamp(
    home_store, fixtures_dir, tmp_path, gate_on
):
    sid = "apr2"
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(home_store, sid, plan)
    cli.cmd_plan_review(
        ns(session=sid, verdict="pass", reviewer="thinker", concerns=None, note="",
           target=None, plan_digest=_sha256_file(plan)),
        store=home_store,
    )
    rendering = _write_rendering(tmp_path, "essence text", plan_path=plan)
    _present_essence(home_store, sid, rendering)
    cli.cmd_confirm_delivery(
        ns(session=sid, by="fedor", note="hook not installed in test",
           escape_reason=delivery.ESCAPE_HOOK_NOT_INSTALLED), store=home_store,
    )
    d = cli.cmd_approve(ns(session=sid, by="user"), store=home_store)
    assert d.node == Node.APPROVED.value


def _approval_case(store, fixtures_dir, tmp_path):
    sid = "bound-approval"
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, sid, plan)
    assert cli.cmd_plan_review(
        ns(session=sid, verdict="pass", reviewer="thinker", concerns=None, note="",
           target=None, plan_digest=_sha256_file(plan)), store=store).ok
    return sid, plan, _write_rendering(tmp_path, "essence text", plan_path=plan)


def test_user_approval_key_is_an_exact_replay_not_an_escape(home_store, fixtures_dir, tmp_path, gate_on):
    sid, plan, rendering = _approval_case(home_store, fixtures_dir, tmp_path)
    d = _present_essence(home_store, sid, rendering)
    assert d.ok
    pid = d.data["presentation_id"]
    def approve(by="user", key=pid, skipped=None):
        return cli.cmd_approve(ns(session=sid, by=by, presentation_id=key, skip_optional=skipped),
                               store=home_store)
    assert not approve().ok
    assert cli.cmd_confirm_delivery(
        ns(session=sid, by="customer", note="direct", escape_reason=delivery.ESCAPE_DELIVERED_OUT_OF_BAND),
        store=home_store).ok
    assert not approve(key="obsolete").ok
    assert not approve(by="agent").ok
    assert approve().ok
    saved = home_store.load(sid).to_dict()
    assert approve().data["replayed"]
    assert not approve(by="delegate").ok
    assert not approve(skipped=[1]).ok
    assert not approve(key="old").ok
    with open(plan, "a") as out:
        out.write("\n# fresh request\n")
    assert not approve().ok
    assert home_store.load(sid).to_dict() == saved


def test_before_show_rejects_approval_blockers_without_changing_session(
        home_store, fixtures_dir, tmp_path, gate_on, monkeypatch):
    sid, _, rendering = _approval_case(home_store, fixtures_dir, tmp_path)
    before = home_store.load(sid).to_dict()
    monkeypatch.setattr(gates, "protected_grant_blockers", lambda *_: ["protected path"])
    from agentctl import plugins
    monkeypatch.setattr(plugins, "plugin_gate_blockers",
                        lambda _, gate: ["plugin mismatch"] if gate == "plan_approval" else [])
    d = _present_essence(home_store, sid, rendering)
    assert not d.ok and "plugin mismatch" in d.data["blockers"]
    assert "protected path" not in d.data["blockers"]
    assert d.data["protected_decisions"] == ["protected path"]
    assert home_store.load(sid).to_dict() == before


def test_change_during_writer_cannot_rebind_receipt(home_store, fixtures_dir, tmp_path, gate_on, monkeypatch):
    from agentctl import cli_plan
    sid, plan, rendering = _approval_case(home_store, fixtures_dir, tmp_path)
    def moved(*args, **kwargs):
        with open(plan, "a") as out:
            out.write("\n# changed while rendering\n")
        return {}, None
    monkeypatch.setattr(cli_plan, "_present_writer_gate", moved)
    d = _present_essence(home_store, sid, rendering)
    assert not d.ok and "changed" in d.detail
    assert not home_store.load(sid).plan_presentations


def test_essence_receipt_without_delivery_stamp_still_blocks_approve(
    home_store, fixtures_dir, tmp_path, gate_on
):
    """The residual this stage exists to close: registering a presentation
    receipt alone — with no delivery proof — must never let approve through,
    even though present-plan itself always returns ok=True (it only stamps a
    RECEIPT, never delivery). If this test ever passes approve, the ask-less
    bypass is re-opened."""
    sid = "apr3"
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(home_store, sid, plan)
    cli.cmd_plan_review(
        ns(session=sid, verdict="pass", reviewer="thinker", concerns=None, note="",
           target=None, plan_digest=_sha256_file(plan)),
        store=home_store,
    )
    rendering = _write_rendering(tmp_path, "essence text", plan_path=plan)
    d_present = _present_essence(home_store, sid, rendering)
    assert d_present.ok is True  # presentation itself succeeds...

    d = cli.cmd_approve(ns(session=sid, by="user"), store=home_store)
    assert d.ok is False
    assert d.node == Node.PLAN_READY.value  # ...but approve still refuses
    assert any("delivery" in b for b in d.data["blockers"])
