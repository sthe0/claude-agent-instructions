#!/usr/bin/env python3
"""Measure the rendered byte shapes the presentation caps are calibrated against.

For each plan file passed as an argument, renders the two essence shapes
present-plan can demand:

  pointer_essence — the pointer-form essence of a first presentation: one
      manifest pointer line per block the plan has plus one stage-floor line
      per stage, the required lines of the pointer-form gate (the manifest
      bodies live in the hash-bound files, not the rendering);
  delta_essence   — the same shape after a replan: the stage register pointer,
      the changed floors, the replan-delta line, a three-stage changed-set
      rendered in full (the largest stages by rendered bytes), and the
      grants manifest re-rendered with a grants-delta section (the widest
      plan's grants-delta) so the grants pointer line carries the
      delta-augmented count.

Writes cap-basis.json: {plans: [{name, bytes, pointer_essence_bytes,
delta_essence_bytes}], max_bytes, chosen_cap}, where max_bytes is the largest
essence measured and chosen_cap the smallest multiple of 4096 at or above
2 * max_bytes — the measured-margin form of memory-index-max-bytes.
PLAN_PRESENTATION_ESSENCE_CAP_BYTES in scripts/agentctl/state.py equals
chosen_cap exactly (pinned by scripts/tests/test_presentation_caps.py, which
imports the constant and compares it against this file's output).

Run: python3 scripts/measure-essence-shapes.py <plan.toml>... [--out PATH]
Default --out: /home/the0/claude-agent-instructions-planview-redesign.inputs/cap-basis.json
"""

import argparse
import hashlib
import json
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentctl import grounding_gate, presentation_manifests, premise  # noqa: E402
from agentctl.cli_common import _generalizations_block  # noqa: E402
from agentctl.plan import PlanError, grants_delta_entries, load_plan, parse_plan  # noqa: E402
from agentctl.render import render_grants_manifest, render_stage_fields  # noqa: E402

DEFAULT_OUT = Path(
    "/home/the0/claude-agent-instructions-planview-redesign.inputs/cap-basis.json")

MEASURE_SESSION = "01234567-0000-4000-8000-measure0001"
# The widest plans carry their meta done_criterion as a hash-bound parts ref
# whose .parts tree ships with the plan source, not in the measurement inputs;
# the placeholder below substitutes it at raw-TOML level (2 kB, an upper
# bound on any real criterion text) so the plan-level fields measured here —
# per-stage floors, grants, stage renderings — keep their true bytes.
PLACEHOLDER_DONE_CRITERION = "measured placeholder done criterion. " * 64


def _load_doc(plan_path: Path):
    try:
        return load_plan(plan_path, strict=False)
    except PlanError:
        with plan_path.open("rb") as fh:
            data = tomllib.load(fh)
        meta = data.setdefault("meta", {})
        if isinstance(meta.get("done_criterion"), dict):
            meta["done_criterion"] = PLACEHOLDER_DONE_CRITERION
        return parse_plan(data, strict=False)


def _manifest_texts(doc, plan_sha: str, grants_delta=None) -> list[tuple[str, str]]:
    """The (kind, text) pairs the pointer-form rendering points at — the same
    activation as compose_manifests (a block the plan does not have writes no
    manifest), with a grants-delta section inside the grants manifest when one
    is passed."""
    texts = []
    grants, _head = render_grants_manifest(doc, "en", plan_sha, grants_delta=grants_delta)
    if grants:
        texts.append(("grants", grants))
    elements = [premise.OrderElement(id=f"order-{s.index}", element=f"element {s.index}",
                                     disposition="covered", stage=s.index)
                for s in doc.stages]
    coverage = premise.render_coverage_block(elements, len(doc.stages), locale="en")
    if coverage:
        texts.append(("coverage", coverage))
    try:
        generalizations = _generalizations_block(doc)
    except Exception:
        generalizations = ""
    if generalizations:
        texts.append(("generalizations", generalizations))
    overrides = grounding_gate.overrides_block(doc, "en")
    if overrides:
        texts.append(("overrides", overrides))
    return texts


def _pointer_lines(texts, plan_sha: str) -> list[str]:
    lines = []
    for kind, text in texts:
        path = presentation_manifests.manifest_path(MEASURE_SESSION, plan_sha,
                                                     kind, "en")
        sha = hashlib.sha256(text.encode()).hexdigest()
        lines.append(presentation_manifests.pointer_line(kind, str(path), sha,
                                                        len(text.splitlines())))
    return lines


def measure(plan_path: Path) -> dict:
    raw = plan_path.read_bytes()
    doc = _load_doc(plan_path)
    plan_sha = hashlib.sha256(raw).hexdigest()

    changed = sorted(doc.stages, key=lambda s: -len(render_stage_fields(doc, s.index).encode()))[:3]
    grown = sorted(s.index for s in changed)
    grants_delta = grants_delta_entries(doc, doc, set(grown))
    grants_delta["superseded"] = plan_sha

    pointer_texts = _manifest_texts(doc, plan_sha)
    floor_lines = presentation_manifests.stage_floor_lines(doc)
    pointer_lines = _pointer_lines(pointer_texts, plan_sha)
    pointer_essence = "\n".join([plan_path.name] + pointer_lines + floor_lines)

    delta_texts = _manifest_texts(doc, plan_sha, grants_delta=grants_delta)
    visible, register, delta_line = presentation_manifests.presentation_floor(doc, {
        "superseded": plan_sha, "changed_stages": grown, "grants_expanded": grown,
        "unchanged_count": len(doc.stages) - len(changed),
    })
    delta_pointer_lines = _pointer_lines(delta_texts, plan_sha)
    path = presentation_manifests.manifest_path(MEASURE_SESSION, plan_sha, register["kind"], "en")
    delta_pointer_lines.append(presentation_manifests.pointer_line(
        register["kind"], str(path), hashlib.sha256(register["text"].encode()).hexdigest(),
        register["count"]))
    changed_full = [render_stage_fields(doc, s.index) for s in changed]
    delta_essence = "\n".join([plan_path.name] + delta_pointer_lines + visible
                              + [delta_line] + changed_full)

    return {
        "name": plan_path.name,
        "bytes": len(raw),
        "pointer_essence_bytes": len(pointer_essence.encode()),
        "delta_essence_bytes": len(delta_essence.encode()),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("plans", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()

    measured = [measure(p) for p in args.plans]
    max_bytes = max(max(m["pointer_essence_bytes"], m["delta_essence_bytes"])
                    for m in measured)
    chosen_cap = -(-2 * max_bytes // 4096) * 4096
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(
        {"plans": measured, "max_bytes": max_bytes, "chosen_cap": chosen_cap},
        indent=2) + "\n")
    print(f"max_bytes={max_bytes} chosen_cap={chosen_cap} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
