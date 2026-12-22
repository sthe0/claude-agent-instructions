"""The file side of the pointer-form presentation (planview redesign): the four
engine-generated blocks an essence used to carry inline — per-stage grants,
scope coverage, new generalizations, grounding overrides — become hash-bound
manifest files under the session's evidence area, named by the essence through
one pointer line each.

The manifest bytes are deterministic over (plan bytes, venue, remote head,
locale) — never a timestamp, never a session id inside the text — so the same
plan presented twice binds the same files, and the regenerate-and-compare at
stamp (bytes on disk must equal the block regenerated for THIS plan version,
and must hash to the sha256 the pointer line states) can never be satisfied by
a stale or tampered file. The pointer lines and the per-stage floor lines are
deliberately locale-NEUTRAL machine tokens: the localized prose lives inside
the manifest, so the bytes the user is shown and the bytes the stamp verifies
cannot drift apart across locales."""
from __future__ import annotations

from pathlib import Path

from .state import (
    MANIFEST_BLOCK_KINDS,
    MANIFEST_POINTER_LINE_FMT,
    REPLAN_DELTA_LINE_FMT,
    STAGE_FLOOR_LINE_FMT,
    resolve_locale,
)

MANIFEST_LEAF = "presentations"
MANIFEST_CLOSE_LINE = "[manifest-close]"


def manifest_dir(session_id: str) -> Path:
    """`<evidence root>/<session>/presentations/` — the presentation-specific
    subdirectory under the evidence root cli_common._evidence_session_dir
    resolves (never ~/.claude-agent/plans; grants.validate_add_dir refuses that
    and every tracked-repo path)."""
    from .cli_common import _evidence_session_dir

    return _evidence_session_dir(session_id, MANIFEST_LEAF)


def manifest_filename(plan_sha256: str, kind: str, locale: str) -> str:
    return f"{plan_sha256[:12]}-{kind}-{locale}.txt"


def manifest_path(session_id: str, plan_sha256: str, kind: str, locale: str) -> Path:
    return manifest_dir(session_id) / manifest_filename(plan_sha256, kind, locale)


def pointer_line(kind: str, path: str, sha256: str, count: int) -> str:
    return MANIFEST_POINTER_LINE_FMT.format(kind=kind, path=path, sha256=sha256, count=count)


def round_floor(s) -> str:
    rule = getattr(s, "pr_rounds", None)
    if not rule:
        return ""
    return f"[pr-rounds] stage={s.index} target={rule.target} limit={rule.limit} stop={rule.stop}"


def stage_floor_lines(doc) -> list[str]:
    """One floor line per stage — the floor the verbatim blocks used to give the
    reader for free, preserved at pointer granularity: every stage named, its
    check named by digest. The check is the stage's verify_command when it has
    one, else its done criterion; `kind` names which, `len` is the character
    length and `sha256` the first 12 hex of sha256 over the UTF-8 bytes of the
    check's whitespace-collapsed text — the same 12-hex name form the manifest
    filenames and the replan delta line use (the manifest pointer lines carry
    the full 64-hex digest)."""
    import hashlib

    lines = []
    for s in doc.stages:
        kind = "verify_command" if s.criterion.verify_command else "done_criterion"
        check = _collapse(s.criterion.verify_command or s.criterion.done_criterion)
        floor = STAGE_FLOOR_LINE_FMT.format(
            index=s.index, kind=kind, len=len(check),
            digest=hashlib.sha256(check.encode("utf-8")).hexdigest()[:12])
        terms = round_floor(s)
        lines.append(f"{floor} {terms}" if terms else floor)
    return lines


def presentation_floor(doc, delta=None):
    """Keep the first presentation complete. Bind the full list of checks
    on a replan and show only current rows that need a fresh decision."""
    floors = stage_floor_lines(doc)
    if not delta:
        return floors, None, None
    changed = set(delta["changed_stages"])
    visible = []
    register = []
    for stage, floor in zip(doc.stages, floors, strict=True):
        if stage.index in changed:
            visible.append(floor)
        register.extend((floor, _collapse(stage.title),
                         stage.criterion.verify_command or stage.criterion.done_criterion, ""))
    register.append(f"{MANIFEST_CLOSE_LINE} stages={len(floors)}")
    entry = {"kind": "stages", "count": len(floors), "text": "\n".join(register) + "\n"}
    line = REPLAN_DELTA_LINE_FMT.format(superseded=delta["superseded"][:12],
                                       count=delta["unchanged_count"])
    for name in ("removed_stages", "grants_expanded", "grants_reduced"):
        if delta.get(name):
            line += f" {name}=" + ",".join(map(str, delta[name]))
    return visible, entry, line


def compose_manifests(state, bag, doc, *, locale: str, plan_sha256: str):
    """The four blocks in manifest form for this plan version: one entry dict
    {kind, text, count} per block the plan actually HAS (same activation as the
    old verbatim containment checks — a plan with no grants writes no grants
    manifest, a session with no order bag writes no coverage manifest), in
    MANIFEST_BLOCK_KINDS order, plus the remote head the grants manifest
    embedded (None when no grants manifest was composed)."""
    from . import plugins_premise, grounding, grounding_gate
    from .cli_common import _generalizations_block
    from .render import render_grants_manifest

    locale = resolve_locale(locale)
    entries: list[dict] = []
    head = None
    if _plan_has_any_grants(doc):
        text, head = render_grants_manifest(doc, locale, plan_sha256)
        entries.append({"kind": "grants", "text": text, "count": len(doc.stages)})
    if bag is not None:
        block = plugins_premise.coverage_block(state, bag, doc=doc, locale=locale)
        if block:
            entries.append({"kind": "coverage", "text": _coverage_manifest(block, doc, bag),
                            "count": _order_element_count(bag)})
    if grounding.is_substantive(doc):
        block = _generalizations_block(doc, locale)
        entries.append({"kind": "generalizations", "text": _generalizations_manifest(block),
                        "count": _generalization_count(block)})
        entries.append({"kind": "overrides",
                        "text": _overrides_manifest(doc, grounding_gate, locale),
                        "count": _override_count(doc, grounding_gate)})
    return entries, head


def _overrides_manifest(doc, grounding_gate, locale: str) -> str:
    count = _override_count(doc, grounding_gate)
    return (grounding_gate.overrides_block(doc, locale).rstrip("\n")
            + f"\n{MANIFEST_CLOSE_LINE} overrides={count}\n")


def _plan_has_any_grants(doc) -> bool:
    from .plan import plan_has_any_grants

    return plan_has_any_grants(doc)


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _coverage_manifest(block: str, doc, bag) -> str:
    """The coverage block plus a `why` line per covered element — what the
    covering stage is — plus the closing counts line. The `why` lines come from
    the plan (stage titles), never hand-maintained."""
    stage_titles = {s.index: s.title for s in doc.stages}
    covered = []
    from . import premise

    for element in premise.order_elements_from_dicts(bag.get("order_elements", [])):
        if element.disposition == "covered" and element.stage in stage_titles:
            covered.append((element.element, element.stage))
    lines = [block.rstrip("\n")]
    lines += [f"- why: stage {n} — {_collapse(stage_titles[n])}" for _, n in covered]
    covered_n = len(covered)
    cut_n = _cut_count(bag)
    risks_n = sum(1 for line in block.splitlines() if line.startswith("- accepted risk:"))
    lines.append(f"{MANIFEST_CLOSE_LINE} elements={covered_n + cut_n} "
                 f"covered={covered_n} cut={cut_n} accepted_risks={risks_n}")
    return "\n".join(lines) + "\n"


def _cut_count(bag) -> int:
    from . import premise

    return sum(1 for e in premise.order_elements_from_dicts(bag.get("order_elements", []))
               if e.disposition == "cut")


def _order_element_count(bag) -> int:
    from . import premise

    return len(premise.order_elements_from_dicts(bag.get("order_elements", [])))


def _generalizations_manifest(block: str) -> str:
    return block.rstrip("\n") + f"\n{MANIFEST_CLOSE_LINE} generalizations={_generalization_count(block)}\n"


def _generalization_count(block: str) -> int:
    lines = [line for line in block.splitlines()
             if line.startswith("- ") and "none:" not in line]
    return len(lines)


def _override_count(doc, grounding_gate) -> int:
    from .grounding_gate import stage_override

    return sum(1 for s in doc.stages if stage_override(s) is not None)


def coverage_manifest_sha256(state, bag, doc, locale: str = "en") -> str | None:
    """The sha256 of the coverage manifest as regenerated NOW for the live plan
    and order bag — the approve-side re-derivation for a pointer-form receipt:
    the binding the essence stated at present time must still name these bytes,
    exactly like coverage_block_missing_lines re-derives the block for a
    verbatim-form receipt. None when no coverage manifest composes (no order
    bag / no block)."""
    if bag is None:
        return None
    from . import plugins_premise

    block = plugins_premise.coverage_block(state, bag, doc=doc, locale=locale)
    if not block:
        return None
    import hashlib

    text = _coverage_manifest(block, doc, bag)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def approve_manifest_blockers(state, bag, doc, receipt) -> list[str]:
    """Approve-time containment for a pointer-form receipt: every manifest the
    essence bound must still be on disk hashing to the sha256 its pointer line
    stated, the pointer line must actually sit in the rendered essence, and the
    coverage manifest regenerated from CURRENT state (the same drift semantics
    the verbatim arm's coverage_block_missing_lines gives) must still hash to
    the binding. A manifest that cannot be looked at — missing, altered, or
    drifted by a later order-bag move — is a blocker carrying the re-present
    route, never a silent pass. Regeneration runs in the receipt's RECORDED
    locale, so a locale mismatch between present and approve cannot pass
    containment. Receipts with no manifest data never reach this: the caller
    dispatches on the receipt's own shape."""
    import hashlib

    locale = getattr(receipt, "locale", "") or "en"
    blockers: list[str] = []
    bindings = receipt.manifests or []
    for entry in bindings:
        path = Path(entry.get("path", ""))
        data = path.read_bytes() if path.is_file() else None
        if data is None:
            blockers.append(
                f"the presented essence binds a {entry.get('kind')} manifest that "
                f"is missing at {path} — re-present with `agentctl present-plan "
                "--kind essence`"
            )
            continue
        if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
            blockers.append(
                f"the presented essence binds a {entry.get('kind')} manifest whose "
                f"bytes no longer hash to the sha256 the pointer line states "
                f"({path}) — re-present with `agentctl present-plan --kind "
                "essence`"
            )
        if pointer_line(entry.get("kind"), entry.get("path", ""),
                        entry.get("sha256", ""),
                        entry.get("count", 0)) not in receipt.rendering_text:
            blockers.append(
                f"the presented essence does not carry the pointer line for its "
                f"{entry.get('kind')} manifest — re-present with `agentctl "
                "present-plan --kind essence`"
            )
    coverage_entry = next((m for m in bindings if m.get("kind") == "coverage"), None)
    fresh = coverage_manifest_sha256(state, bag, doc, locale=locale)
    if fresh is not None and (coverage_entry is None
                              or coverage_entry.get("sha256") != fresh):
        blockers.append(
            "the presented essence binds a coverage manifest that no longer "
            "matches the live order bag (an element was covered, cut or "
            "risk-accepted after it was presented) — re-present with "
            "`agentctl present-plan --kind essence`"
        )
    return blockers


def _write_bytes(path: Path, data: bytes) -> None:
    """The single write seam — a test monkeypatches this to stand in for a
    concurrent writer between the manifest write and the read-back rehash."""
    path.write_bytes(data)


def bind_manifests(session_id: str, entries: list[dict], locale: str, plan_sha256: str):
    """Write each manifest (idempotently — bytes are deterministic) and return
    the receipt-side bindings: one {kind, path, sha256, count} per entry, the
    sha256 of the bytes ON DISK after the write, re-read through the same
    helper the stamp-time rehash uses. Refuses (returns problems) when a file
    already on disk does not equal the block regenerated for this plan version
    (stale or tampered — never silently overwritten) or when the read-back
    hash does not match the regenerated content's hash."""
    directory = manifest_dir(session_id)
    directory.mkdir(parents=True, exist_ok=True)
    import hashlib

    bindings = []
    problems = []
    for entry in entries:
        path = directory / manifest_filename(plan_sha256, entry["kind"], locale)
        data = entry["text"].encode("utf-8")
        if path.is_file() and path.read_bytes() != data:
            problems.append(
                f"manifest {entry['kind']} at {path} does not equal the block "
                "regenerated for this plan version — remove or inspect the file "
                "and re-run present-plan"
            )
            continue
        if not path.is_file():
            _write_bytes(path, data)
        on_disk = path.read_bytes()
        if hashlib.sha256(on_disk).hexdigest() != hashlib.sha256(data).hexdigest():
            problems.append(
                f"manifest {entry['kind']} at {path} does not hash to the sha256 "
                "the pointer line states — stamping nothing"
            )
            continue
        bindings.append({"kind": entry["kind"], "path": str(path),
                         "sha256": hashlib.sha256(on_disk).hexdigest(),
                         "count": entry["count"]})
    return bindings, problems
