"""Per-kind presentation caps (planview redesign stage 4): the full/order/
replan_diff kinds keep the 64 KiB rendering cap; the essence kind (the pointer
form and its replan-delta shape) gets its own cap calibrated by
scripts/measure-essence-shapes.py — the constant equals cap-basis.json's
chosen_cap exactly, and a full-kind rendering in the 64 KiB-to-essence-cap band
is refused while its pointer essence passes."""
from __future__ import annotations

import hashlib
import json
import os
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli, state as state_mod
from agentctl.state import (PLAN_PRESENTATION_ESSENCE_CAP_BYTES,
                             PLAN_PRESENTATION_KIND_ESSENCE,
                             PLAN_PRESENTATION_KIND_FULL,
                             PLAN_PRESENTATION_RENDERING_CAP_BYTES)
from conftest import declare_venue
from test_manifest_approve_gate import (
    _cover, _rendering, _to_plan_ready, armed_presentation, ns,
)

# Re-measure the six plans from e4175c7c with scripts/measure-essence-shapes.py
# whenever the required lines change. The fixture keeps their byte counts
# in size order and replaces source names with labels after measurement.
CAP_BASIS_PATH = Path(os.environ.get(
    "AGENTCTL_CAP_BASIS", Path(__file__).parent / "fixtures/presentation-cap-basis.json"))

_PLAN = """\
[meta]
weight_class = "small_change"
task_id = "demo-caps"
goal = "Demonstrate the per-kind caps"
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


def test_essence_cap_equals_measured_basis():
    basis = json.loads(CAP_BASIS_PATH.read_text(encoding="utf-8"))
    assert PLAN_PRESENTATION_ESSENCE_CAP_BYTES == basis["chosen_cap"]
    assert basis["chosen_cap"] >= 2 * basis["max_bytes"]
    assert basis["chosen_cap"] % 4096 == 0
    # the basis covers both essence shapes for every measured plan
    assert basis["plans"] and all(
        {"name", "bytes", "pointer_essence_bytes", "delta_essence_bytes"} == set(p)
        for p in basis["plans"])
    largest = max(max(p["pointer_essence_bytes"], p["delta_essence_bytes"]) for p in basis["plans"])
    assert basis["max_bytes"] == largest
    assert basis["chosen_cap"] == ((2 * largest + 4095) // 4096) * 4096


def test_full_kind_cap_unchanged_64k():
    assert PLAN_PRESENTATION_RENDERING_CAP_BYTES == 64 * 1024
    assert PLAN_PRESENTATION_ESSENCE_CAP_BYTES > PLAN_PRESENTATION_RENDERING_CAP_BYTES


def test_full_rendering_in_band_refused_while_pointer_essence_passes(store, tmp_path,
                                                                      armed_presentation):
    """A rendering sized in the 64 KiB-to-essence-cap band: the FULL kind
    refuses it (its own 64 KiB cap, today's message), the pointer ESSENCE of
    the same plan passes under the measured cap."""
    plans = tmp_path / "plans"
    plans.mkdir()
    plan = plans / "demo-caps.toml"
    plan.write_text(declare_venue(_PLAN, tmp_path), encoding="utf-8")
    _to_plan_ready(store, "pc1", str(plan))
    _cover(store, "pc1", id="O1", element="the order this plan answers")

    def rendering_with(pad):
        return _rendering(tmp_path, "Summary.\n" + pad, "pc1.txt")

    def present(kind, rendering):
        return cli.cmd_present_plan(
            ns(session="pc1", kind=kind, rendering_file=rendering,
               emit_skeleton=False), store=store)

    # discover the required pointer/floor lines from one refusal, then size the
    # rendering into the band: strictly over the full cap, under the essence cap
    probe = present(PLAN_PRESENTATION_KIND_ESSENCE, rendering_with(""))
    assert probe.ok is False
    lines = list((probe.data or {}).get("pointer_lines") or []) \
        + list((probe.data or {}).get("floor_lines") or [])
    assert lines
    band_lo, band_hi = 64 * 1024, PLAN_PRESENTATION_ESSENCE_CAP_BYTES
    pad = "x" * (band_lo // 2)
    rendering = _rendering(tmp_path, "Summary.\n" + pad + "\n" + "\n".join(lines)
                           + "\n" + "y" * (band_lo // 2), "pc1.txt")
    size = Path(rendering).stat().st_size
    assert band_lo < size <= band_hi, size

    full = present(PLAN_PRESENTATION_KIND_FULL, rendering)
    assert full.ok is False
    assert "over the" in full.detail and "cap" in full.detail

    essence = present(PLAN_PRESENTATION_KIND_ESSENCE, rendering)
    assert essence.ok is True, essence.detail


def test_cap_rationale_recorded_beside_constants():
    src = Path(state_mod.__file__).read_text(encoding="utf-8")
    anchor = "PLAN_PRESENTATION_ESSENCE_CAP_BYTES = "
    i = src.index(anchor)
    comment = src[:i].splitlines()[-14:]
    assert any("measure-essence-shapes.py" in line for line in comment)
    assert any("cap-basis.json" in line for line in comment)
    j = src.index("PLAN_PRESENTATION_RENDERING_CAP_BYTES = ")
    assert "64 * 1024" in src[j:src.index("\n", j)]
