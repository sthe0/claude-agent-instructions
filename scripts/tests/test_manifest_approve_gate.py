"""Approve-side containment for the pointer-form presentation (planview
redesign stage 3): the premise plugin's part-5 essence-coverage check restated
to the pointer form, fail-closed, dispatching on the receipt's own shape — a
receipt WITH manifest data is verified against its bindings (each manifest
re-hashed on disk, its pointer line in the essence, the coverage manifest
regenerated from current state in the receipt's recorded locale), a receipt
WITHOUT manifest data (every pre-manifest session resumed under the new
engine) keeps today's verbatim line-containment byte-identical. Approval
semantics are otherwise unchanged: approve binds the plan digest and
grants_sha256, never essence prose."""
from __future__ import annotations

import hashlib
import json
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli, plugins_premise
from agentctl.plan import load_plan
from agentctl.render import render_plan_grants
from agentctl.state import PLAN_PRESENTATION_KIND_ESSENCE
from conftest import venue_plan

_PLAN_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "plan_two_stage.toml"

# The fake headless delivery channel (test_headless_delivery's): answers every
# delivery, so a presented essence carries the out-of-band delivery proof
# approve's presentation gate demands. Without it approve is refused on "no
# delivery proof" regardless of the premise containment under test here.
CHANNEL_SCRIPT = """\
import pathlib, sys

here = pathlib.Path(__file__).parent
saved = here / "saved"
saved.mkdir(exist_ok=True)
kind = sys.argv[1]
data = sys.stdin.buffer.read()
(saved / f"{len(list(saved.iterdir())):03d}.{kind}").write_bytes(data)
print("approve")
"""


@pytest.fixture
def delivery_home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    try:
        from agentctl import delivery_channel
    except ImportError:
        delivery_channel = None
    if delivery_channel is not None:
        monkeypatch.setattr(delivery_channel, "CONFIG_NAME", "delivery-channel.toml")
    return home


@pytest.fixture
def channel(tmp_path, delivery_home) -> Path:
    cdir = tmp_path / "channel"
    cdir.mkdir()
    script = cdir / "channel.py"
    script.write_text(CHANNEL_SCRIPT, encoding="utf-8")
    (delivery_home / "delivery-channel.toml").write_text(
        f"command = [{json.dumps(sys.executable)}, {json.dumps(str(script))}]\n",
        encoding="utf-8")
    return cdir


@pytest.fixture
def home_store(delivery_home):
    """A store under the patched agent home: the channel delivery stamp is
    written through config_root.resolve_agentctl_state_file, which resolves the
    session's state file under the home — a store elsewhere would leave the
    channel's answer unstamped and approve refused on delivery proof."""
    from agentctl.store import FileStateStore

    return FileStateStore(delivery_home / "agentctl" / "state")


def ns(**kw) -> Namespace:
    return Namespace(**kw)


@pytest.fixture
def armed_presentation(monkeypatch):
    """Both knobs on BEFORE classify: the premise plugin (which owns the order
    bag and the part-5 check) arms at classify time, and the presentation gate
    must be live for present to stamp pointer manifests. conftest forces both
    off suite-wide."""
    monkeypatch.setenv("AGENTCTL_PREMISE", "1")
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "1")


@pytest.fixture
def weight_class_armed(monkeypatch):
    """The production arming route: conftest's AGENTCTL_PREMISE=0 dropped, so
    the plugin arms on SUBSTANTIVE weight class alone — the R5(b) legacy
    receipt is gated by a plugin nobody hand-armed."""
    monkeypatch.delenv("AGENTCTL_PREMISE", raising=False)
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
    cli.cmd_plan(ns(session=sid), store=store)
    cli.cmd_submit_plan(ns(session=sid, plan=plan), store=store)


def _cover(store, sid, *, id, element, stage=1) -> None:
    cli.cmd_order_raise(ns(session=sid, id=id, element=element), store=store)
    cli.cmd_order_dispose(ns(session=sid, id=id, as_="covered", stage=stage,
                             reason="covered by the fixture stage"), store=store)


def _rendering(tmp_path, text, name) -> str:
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
            ns(session=sid, kind=PLAN_PRESENTATION_KIND_ESSENCE,
               rendering_file=rendering, emit_skeleton=False, **extra),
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


def _receipt(store, sid):
    return [p for p in store.load(sid).plan_presentations
            if p.kind == PLAN_PRESENTATION_KIND_ESSENCE][-1]


def _bag(store, sid):
    return store.load(sid).plugins["premise"]


def _blockers(store, sid):
    state = store.load(sid)
    return plugins_premise.premise_blockers(state, _bag(store, sid))


def _declared_venue_plan(fixtures_dir, tmp_path) -> str:
    return str(venue_plan(fixtures_dir / "plan_two_stage.toml",
                          tmp_path / "declared-venue", tmp_path))


def _presented(store, fixtures_dir, tmp_path, sid, *, cover=True, **extra):
    """Plan ready, order covered, pointer-form essence stamped."""
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, sid, plan)
    if cover:
        _cover(store, sid, id="O1", element="the order this plan answers")
    rendering = _rendering(tmp_path, "Summary of the plan.", f"{sid}.txt")
    d = _present(store, sid, rendering, **extra)
    assert d.ok is True, d.detail
    return plan, rendering, _receipt(store, sid)


# --- the pointer arm: verified against current state, fail-closed ---------------


def test_approve_verifies_pointers_against_current_state(store, fixtures_dir, tmp_path,
                                                          armed_presentation):
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "ag1")
    assert receipt.manifests, "pointer-form receipt must bind manifests"
    for m in receipt.manifests:
        assert hashlib.sha256(Path(m["path"]).read_bytes()).hexdigest() == m["sha256"]
    assert _blockers(store, "ag1") == []

    # an order element covered AFTER the presentation: the coverage manifest
    # regenerated from current state no longer hashes to the stated binding
    _cover(store, "ag1", id="O2", element="a late-covered element", stage=2)
    stale = _blockers(store, "ag1")
    assert any("no longer matches the live order bag" in b for b in stale), stale

    # the re-present route works: the old manifest file names this plan version,
    # so it is removed first (exactly what the stamp's stale-file refusal says)
    for m in receipt.manifests:
        Path(m["path"]).unlink()
    rendering2 = _rendering(tmp_path, "Re-presented essence.", "ag1-2.txt")
    d = _present(store, "ag1", rendering2)
    assert d.ok is True, d.detail
    assert _blockers(store, "ag1") == []


def test_approve_fails_closed_on_missing_manifest(store, fixtures_dir, tmp_path,
                                                   armed_presentation):
    _, _, receipt = _presented(store, fixtures_dir, tmp_path, "ag2")
    coverage = next(m for m in receipt.manifests if m["kind"] == "coverage")
    Path(coverage["path"]).unlink()
    stale = _blockers(store, "ag2")
    assert any("is missing at" in b and "re-present" in b for b in stale), stale
    d = cli.cmd_approve(ns(session="ag2", by="user"), store=store)
    assert d.ok is False
    assert "missing" in json.dumps(d.data or {})


def test_approve_fails_closed_on_altered_manifest(store, fixtures_dir, tmp_path,
                                                  armed_presentation):
    _, _, receipt = _presented(store, fixtures_dir, tmp_path, "ag3")
    grants = next(m for m in receipt.manifests if m["kind"] == "grants")
    Path(grants["path"]).write_bytes(b"tampered bytes\n")
    stale = _blockers(store, "ag3")
    assert any("no longer hash to the sha256" in b for b in stale), stale
    d = cli.cmd_approve(ns(session="ag3", by="user"), store=store)
    assert d.ok is False


def test_legacy_receipt_keeps_verbatim_containment(store, fixtures_dir, tmp_path,
                                                   armed_presentation):
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, "ag4", plan)
    _cover(store, "ag4", id="O1", element="the order this plan answers")
    state = store.load("ag4")
    text = ("Summary.\n\n" + plugins_premise.coverage_block(state, _bag(store, "ag4"))
            + "\n\n" + render_plan_grants(load_plan(plan), fmt="compact").strip() + "\n")
    d = _present(store, "ag4", _rendering(tmp_path, text, "ag4.txt"), blocks="verbatim")
    assert d.ok is True, d.detail
    receipt = _receipt(store, "ag4")
    assert receipt.manifests is None
    assert _blockers(store, "ag4") == []

    # an element covered after the presentation fails TODAY's verbatim check
    _cover(store, "ag4", id="O2", element="a late-covered element", stage=2)
    stale = _blockers(store, "ag4")
    assert any("does not carry the current scope-coverage block" in b for b in stale), stale


def test_approve_regenerates_in_recorded_locale(home_store, fixtures_dir, tmp_path,
                                                 armed_presentation, channel):
    _, _, receipt = _presented(home_store, fixtures_dir, tmp_path, "ag5", locale="ru")
    assert receipt.locale == "ru"
    coverage = next(m for m in receipt.manifests if m["kind"] == "coverage")
    assert "шаг" in Path(coverage["path"]).read_text(encoding="utf-8")
    # the regeneration must run in the RECORDED locale: an en regeneration of
    # a ru receipt hashes to different bytes and would block a clean approve
    assert _blockers(home_store, "ag5") == []
    d = cli.cmd_approve(ns(session="ag5", by="user"), store=home_store)
    assert d.ok is True, d.detail


def test_approval_binds_digests_not_essence_prose(home_store, fixtures_dir, tmp_path,
                                                   armed_presentation, channel):
    plan, rendering, receipt = _presented(home_store, fixtures_dir, tmp_path, "ag6")
    # The premise plugin checks the manifest, while proof of delivery binds
    # the complete presentation. A prose edit preserves only the former.
    state = home_store.load("ag6")
    state.plan_presentations[-1].rendering_text = \
        receipt.rendering_text.replace("Summary of the plan.", "Entirely different prose.")
    home_store.save(state)
    assert _blockers(home_store, "ag6") == []

    # the plan DIGEST is what approval binds: a plan-bytes touch refuses
    original = Path(plan).read_bytes()
    Path(plan).write_bytes(original + b"\n# touched after presentation\n")
    d = cli.cmd_approve(ns(session="ag6", by="user"), store=home_store)
    assert d.ok is False

    Path(plan).write_bytes(original)
    d = cli.cmd_approve(ns(session="ag6", by="user"), store=home_store)
    assert not d.ok and any("delivery proof is stale" in b for b in d.data["blockers"])
    state.plan_presentations[-1].rendering_text = receipt.rendering_text
    home_store.save(state)
    d = cli.cmd_approve(ns(session="ag6", by="user"), store=home_store)
    assert d.ok is True, d.detail


# --- R5(b): a legacy receipt gates approve with the plugin armed -----------------


def test_legacy_receipt_gates_approve_with_premise_armed(capsys, tmp_path,
                                                        weight_class_armed, channel,
                                                        delivery_home):
    from agentctl.store import FileStateStore

    # under the patched agent home: the channel delivery stamp resolves the
    # session's state file through the home, so the store must live there too
    root = str(delivery_home / "agentctl" / "state")

    def run(*argv):
        rc = cli.main(["--state-root", root, *argv])
        out = capsys.readouterr().out
        return rc, (json.loads(out) if out.strip() else None)

    sid = "ag7"
    run("start", "--session", sid, "--task", "t", "--goal", "g",
        "--done-criterion", "dc", "--criterion-type", "measurable")
    rc, _ = run("classify", "--session", sid, "--architectural")
    assert rc == 0
    state = FileStateStore(root).load(sid)
    assert "premise" in state.plugins  # armed on weight class alone
    run("plan", "--session", sid)
    venue = tmp_path / "plans"
    plan = str(venue_plan(_PLAN_FIXTURE, venue, tmp_path))
    run("submit-plan", "--session", sid, "--plan", plan)
    run("order-raise", "--session", sid, "--id", "O1", "--element", "the order")
    run("order-dispose", "--session", sid, "--id", "O1", "--as", "covered",
        "--stage", "1")

    def present(name):
        state = FileStateStore(root).load(sid)
        doc = load_plan(plan)
        text = ("Summary.\n\n"
                + plugins_premise.coverage_block(state, state.plugins["premise"])
                + "\n\n" + render_plan_grants(doc, fmt="compact").strip() + "\n")
        rendering = tmp_path / name
        rendering.write_text(text, encoding="utf-8")
        rc, d = run("present-plan", "--session", sid, "--kind", "essence",
                    "--rendering-file", str(rendering), "--blocks", "verbatim")
        assert rc == 0, d

    # a legacy receipt (verbatim, no manifest data) gates approve: the order
    # bag moves after the presentation, and approve refuses on the verbatim
    # containment — the old path under the new engine, plugin auto-armed
    present("ag7-a.txt")
    run("order-raise", "--session", sid, "--id", "O2", "--element", "late element")
    run("order-dispose", "--session", sid, "--id", "O2", "--as", "covered",
        "--stage", "2")
    rc, d = run("approve", "--session", sid, "--by", "user")
    assert rc == 1
    assert any("does not carry the current scope-coverage block" in b
               for b in (d.get("data") or {}).get("blockers") or [])

    # re-presented against the CURRENT bag, the legacy receipt lets approve pass
    present("ag7-b.txt")
    rc, d = run("approve", "--session", sid, "--by", "user")
    assert rc == 0, d
    receipt = [p for p in FileStateStore(root).load(sid).plan_presentations
               if p.kind == PLAN_PRESENTATION_KIND_ESSENCE][-1]
    assert receipt.manifests is None  # the gating above was the legacy shape's
