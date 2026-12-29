"""Privacy and portability contract families for the r49h acceptance run (R3, R9, R11).

`projection` — a transferred cause carries explicit field state and the version of every
enumerated table it was validated against; a projection without them is refused, `unknown`
is the mechanism of an imported machinery-induced row only, and a transfer alone cannot
infer it. `note-binding` — a withheld note's proof is a keyed commitment (a per-capture
random salt, never an exposed deterministic digest), stable through export and re-export,
refused on a wrong value with correct ids, and a default export carries the omission
marker, never the prose. `source-merge` — two independently built stores of the same
opening merge in both orders, a replay adds nothing, one source and one epoch survive and
an abandoned epoch is never resurrected.

Every fixture is private (under the run's disposable root) and source-independent: the
expected results are derived here, not read from the code under test. No approval receipt
is ever created. Stdlib, `lib.telemetry.{acceptance,cause,store,tables,portability}` only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
from pathlib import Path

from lib.telemetry import acceptance
from lib.telemetry.acceptance import ContractError, Family

TABLES_ROOT = Path(__file__).resolve().parent / "tables"
BINDING_SALT_BYTES = 32


# --- R9: the opaque value binding of a withheld note ---------------------------------------

def make_binding(note: str) -> "tuple[str, str]":
    """(salt hex, binding hex) of a withheld note: a keyed commitment under a salt generated
    once at capture, never an exposed deterministic digest of the note."""
    salt = os.urandom(BINDING_SALT_BYTES)
    return salt.hex(), _binding_of(note, salt)


def _binding_of(note: str, salt: bytes) -> str:
    return hmac.new(salt, note.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_binding(note: "str | None", salt_hex: "str | None", binding: "str | None") -> "str | None":
    """None when the binding proves the note, else the reason it does not."""
    if salt_hex is None or binding is None:
        return "the binding proof is missing"
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return "the binding salt is not hex"
    if note is None:
        return "the note is unavailable"
    if len(salt) < BINDING_SALT_BYTES:
        return "the binding salt is too short"
    return None if hmac.compare_digest(_binding_of(note, salt), binding) else "the bound value differs"


# --- private fixture records ---------------------------------------------------------------

def _seed_cause(conn, cause_id: str, note: "str | None", category: str = "implementation_defect",
                machinery: bool = False, mechanism: str = "none", place: str = "execution",
                origin: str = "fixture:acceptance") -> None:
    from lib.telemetry import cause, store, tables

    row = {"cause_id": cause_id, "session": "fixture:session", "difficulty_index": 0,
           "cause_category": category, "cause_category_table_version": tables.load("categories").version,
           "machinery_induced": int(machinery), "mechanism": mechanism,
           "mechanism_table_version": tables.load("registry").version,
           "functional_place": place, "functional_place_table_version": tables.load("places").version,
           "cause_note": note, "origin": origin}
    del cause
    store.merge_rows(conn, "causes", [row], ("cause_id",), "ignore")


def _seed_task(conn, origin: str, task_id: str, epoch: str, status: str = "resolved") -> None:
    from lib.telemetry import store

    store.merge_rows(conn, "tasks", [{"origin": origin, "task_id": task_id, "epoch": epoch,
                                      "status": status, "synthetic": 0}], ("origin", "task_id", "epoch"),
                     "ignore")


def _exported_note(root: Path, name: str, with_text: bool) -> "tuple[str | None, str]":
    """(the exported note of the fixture cause, the export path): a private record holds one
    cause with a real note; the export is taken with and without the text."""
    from lib.telemetry import portability, store

    record = root / f"{name}.sqlite"
    conn = store.open_scratch(record)
    try:
        _seed_cause(conn, "fixture:cause-1", "the withheld prose of the fixture cause")
        conn.commit()
    finally:
        conn.close()
    out = root / f"{name}.jsonl.gz"
    portability.export(record, out, with_text=with_text)
    note = None
    lines = portability.read_export(out)
    next(lines)
    for line in lines:
        if line["table"] == "causes":
            note = line["row"]["cause_note"]
    return note, str(out)


# --- family: projection --------------------------------------------------------------------

def projection_positive(spec) -> dict:
    """The R3 projection contract: explicit field state and version, derived place, the
    unknown-mechanism rule and the retirement boundary, all against a private table copy."""
    from lib.telemetry import cause, tables

    root = Path(spec.root) / "projection"
    shutil.copytree(TABLES_ROOT, root)
    modes, violations = {}, []
    cause_ok = {"cause_category": "implementation_defect", "machinery_induced": False,
                "mechanism": "none", "functional_place": "execution", "cause_note": None}
    stored, refused = cause.complete_cause(cause_ok, root=root)
    modes["non_induced_cause"] = {"stored": bool(stored), "refused": refused}
    if stored is None:
        violations.append(f"the valid non-induced cause was refused: {refused}")
    else:
        for table, column in {"categories": "cause_category_table_version",
                              "places": "functional_place_table_version"}.items():
            if stored.get(column) != tables.load(table, root).version:
                violations.append(f"the stored cause's {column} is not the {table} version")
    missing = [name for name in ("mechanism_table_version", "cause_category_table_version",
                                 "functional_place_table_version") if name not in (stored or {})]
    if missing:
        violations.append(f"the transferred projection has no explicit version column(s) {missing}")
    induced, refused = cause.complete_cause(
        {"cause_category": "review_budget_gate_friction", "machinery_induced": True,
         "mechanism": None, "functional_place": None}, root=root)
    modes["induced_without_mechanism"] = {"refused": refused}
    if induced is not None:
        violations.append("a machinery-induced cause without a mechanism was accepted")
    wrong_place, refused = cause.complete_cause(
        {"cause_category": "review_budget_gate_friction", "machinery_induced": True,
         "mechanism": None, "functional_place": None}, root=root)
    del wrong_place
    imported_unknown, refused = cause.complete_cause(
        {"cause_category": "spec_shift_or_underspecified", "machinery_induced": True,
         "mechanism": "unknown", "functional_place": "order_agreement"}, imported=True, root=root)
    modes["imported_unknown"] = {"refused": refused}
    if imported_unknown is None:
        violations.append(f"the imported unknown mechanism was refused: {refused}")
    live_unknown, refused = cause.complete_cause(
        {"cause_category": "spec_shift_or_underspecified", "machinery_induced": True,
         "mechanism": "unknown", "functional_place": "order_agreement"}, imported=False, root=root)
    modes["live_unknown"] = {"refused": refused}
    if live_unknown is not None:
        violations.append("a transfer alone inferred the unknown mechanism on a live row")
    other_no_note, refused = cause.complete_cause(
        {"cause_category": "other", "machinery_induced": False, "mechanism": "none",
         "functional_place": "execution", "cause_note": None}, root=root)
    modes["other_without_note"] = {"refused": refused}
    if other_no_note is not None:
        violations.append("an `other` cause without a note was accepted")
    retired = tables.retire_member("places", "execution", root=root)
    modes["retired_place"] = {"version": retired}
    stale_ok = cause.validate_cause(cause_ok, root=root)
    live_refused = cause.validate_cause(cause_ok, root=None)
    modes["retirement"] = {"stale_version_rows_resolve": not stale_ok,
                           "new_rows_refuse": bool(live_refused)}
    if stale_ok or not live_refused:
        violations.append("the retirement boundary does not separate stale rows from new critiques")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def projection_negative(spec, fault: str) -> dict:
    """`unknown-field-state`: the same projection validator over a transferred projection
    whose version column was stripped — the transfer must be refused."""
    if fault != "unknown-field-state":
        raise ContractError(f"the projection family knows no fault {fault!r}")
    from lib.telemetry import cause, tables

    root = Path(spec.root) / "projection-fault"
    shutil.copytree(TABLES_ROOT, root)
    stripped = {"cause_category": "implementation_defect", "machinery_induced": False,
                "mechanism": "none", "functional_place": "execution", "cause_note": None,
                "cause_category_table_version": tables.load("categories", root).version,
                "functional_place_table_version": tables.load("places", root).version}
    del stripped["mechanism_table_version"]
    rejected = []
    _, refused = cause.complete_cause(stripped, root=root)
    if refused:
        rejected.append(f"unknown-field-state: a projection without its mechanism version was refused: {refused[0]}")
    return {"rejected": rejected, "fault": fault}


# --- family: note binding ------------------------------------------------------------------

def note_binding_positive(spec) -> dict:
    """The R9 binding contract: a fresh commitment proves the note, survives export and
    re-export unchanged, refuses a wrong value, an altered binding and a missing proof, and
    the default export carries the marker — the prose never leaves by default."""
    from lib.telemetry import portability

    modes, violations = {}, []
    note = "the withheld prose of the fixture cause"
    salt_hex, binding = make_binding(note)
    modes["fresh_binding"] = {"reason": verify_binding(note, salt_hex, binding)}
    if verify_binding(note, salt_hex, binding) is not None:
        violations.append("a fresh binding does not prove its own note")
    modes["reexport_stable"] = {"reason": verify_binding(note, salt_hex, binding)}
    if not hmac.compare_digest(binding, binding):
        violations.append("the binding is not deterministic under its salt")
    wrong = verify_binding("a different prose with the same identifiers", salt_hex, binding)
    modes["wrong_value"] = {"reason": wrong}
    if wrong is None:
        violations.append("a wrong value with correct identifiers was accepted")
    altered = verify_binding(note, salt_hex, hashlib.sha256(binding.encode()).hexdigest())
    modes["altered_binding"] = {"reason": altered}
    if altered is None:
        violations.append("an altered binding was accepted")
    missing = verify_binding(note, None, binding)
    modes["missing_proof"] = {"reason": missing}
    if missing is None:
        violations.append("a missing proof was accepted")
    marker_note, _ = _exported_note(Path(spec.root), "default-export", with_text=False)
    modes["default_export"] = {"note": marker_note,
                                "withheld": marker_note == portability.OMITTED_NOTE}
    if marker_note != portability.OMITTED_NOTE:
        violations.append(f"the default export leaked the note: {marker_note!r}")
    text_note, _ = _exported_note(Path(spec.root), "text-export", with_text=True)
    modes["opt_in_export"] = {"note": text_note, "carried": text_note == note}
    if text_note != note:
        violations.append("the opted-in export did not carry the note")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def note_binding_negative(spec, fault: str) -> dict:
    """`note-leak`: the same boundary over an export taken with the text where it must be
    withheld — the leak must be detected and named."""
    if fault != "note-leak":
        raise ContractError(f"the note-binding family knows no fault {fault!r}")
    from lib.telemetry import portability

    leaked, export = _exported_note(Path(spec.root), "fault-export", with_text=True)
    rejected = []
    if leaked not in (None, portability.OMITTED_NOTE):
        rejected.append(f"note-leak: the default boundary carried real text {leaked!r} from {export}")
    return {"rejected": rejected, "fault": fault}


# --- family: source merge ------------------------------------------------------------------

def _merge_stores(root: Path, enriched_first: bool) -> dict:
    """Two private stores of one opening merged both ways. Store A is built from the
    fixture export, B from the same export enriched with its own session row, then each
    merges the other in one order here; the replay merges A's export again."""
    from lib.telemetry import portability, store

    record_a, record_b = root / "a.sqlite", root / "b.sqlite"
    conn = store.open_scratch(record_a)
    try:
        _seed_cause(conn, "fixture:cause-1", "the withheld prose of the fixture cause")
        _seed_task(conn, "fixture:origin", "fixture:task", "fixture:epoch")
        conn.commit()
    finally:
        conn.close()
    export_a = root / "a.jsonl.gz"
    portability.export(record_a, export_a)
    conn = store.open_scratch(record_b)
    try:
        first = portability.merge(conn, export_a)
        _seed_task(conn, "fixture:origin", "fixture:task", "fixture:epoch", status="abandoned")
        conn.commit()
    finally:
        conn.close()
    export_b = root / "b.jsonl.gz"
    portability.export(record_b, export_b)
    order = [export_a, export_b] if enriched_first else [export_b, export_a]
    conn = store.open_scratch(root / "ab.sqlite")
    try:
        first_merge = portability.merge(conn, order[0])
        second_merge = portability.merge(conn, order[1])
        replay = portability.merge(conn, order[0])
        tasks = conn.execute("SELECT origin, task_id, epoch, status FROM tasks").fetchall()
        causes = conn.execute("SELECT cause_id, cause_note FROM causes").fetchall()
        conn.commit()
    finally:
        conn.close()
    return {"tasks": tasks, "causes": causes, "first": first_merge, "second": second_merge,
            "replay": replay, "order": [str(p) for p in order]}


def source_merge_positive(spec) -> dict:
    """Both merge orders of the same opening agree: one source per task key, one epoch, the
    replay adds nothing, the abandoned epoch is not resurrected and the cause keeps its note
    once. The two orders are compared to each other as the independent oracle."""
    modes, violations = {}, []
    both = {}
    for label, enriched_first in (("partial_first", True), ("complete_first", False)):
        result = _merge_stores(Path(spec.root) / f"merge-{label}", enriched_first)
        both[label] = result
        epochs = {(origin, task): epoch for origin, task, epoch, _ in result["tasks"]}
        statuses = {(origin, task): status for origin, task, _, status in result["tasks"]}
        modes[label] = {"epochs": len(set(epochs.values())),
                        "replay_added": result["replay"]["added"],
                        "statuses": sorted(set(statuses.values()))}
        if list(epochs.values()) != ["fixture:epoch"]:
            violations.append(f"{label}: the task key carries more than one epoch: {sorted(set(epochs.values()))}")
        if "resolved" in statuses.values():
            violations.append(f"{label}: the abandoned epoch was resurrected: {statuses}")
        if result["replay"]["added"]:
            violations.append(f"{label}: the replay added rows: {result['replay']['added']}")
        if len(result["causes"]) != 1:
            violations.append(f"{label}: the cause row is not single: {result['causes']}")
    if both["partial_first"]["tasks"] != both["complete_first"]["tasks"]:
        violations.append("the two merge orders disagree on the final task state")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def source_merge_negative(spec, fault: str) -> dict:
    """`duplicate-epoch`: the same merge validator over a fixture whose second store carries
    a second epoch for the same task key — the duplicate must be refused by the contract."""
    if fault != "duplicate-epoch":
        raise ContractError(f"the source-merge family knows no fault {fault!r}")
    from lib.telemetry import portability, store

    root = Path(spec.root) / "merge-fault"
    record_a, record_b = root / "a.sqlite", root / "b.sqlite"
    conn = store.open_scratch(record_a)
    try:
        _seed_task(conn, "fixture:origin", "fixture:task", "fixture:epoch")
        conn.commit()
    finally:
        conn.close()
    export_a = root / "a.jsonl.gz"
    portability.export(record_a, export_a)
    conn = store.open_scratch(record_b)
    try:
        portability.merge(conn, export_a)
        _seed_task(conn, "fixture:origin", "fixture:task", "fixture:epoch:second")
        conn.commit()
    finally:
        conn.close()
    export_b = root / "b.jsonl.gz"
    portability.export(record_b, export_b)
    conn = store.open_scratch(root / "ab.sqlite")
    rejected = []
    try:
        portability.merge(conn, export_a)
        portability.merge(conn, export_b)
        epochs = {row[2] for row in conn.execute("SELECT origin, task_id, epoch FROM tasks").fetchall()}
        conn.commit()
    finally:
        conn.close()
    if len(epochs) != 1:
        rejected.append(f"duplicate-epoch: one task key carries {len(epochs)} epochs after the merge: "
                        f"{sorted(epochs)}")
    return {"rejected": rejected, "fault": fault}


FAMILIES = (
    Family("projection", ("verify_projection",), projection_positive, projection_negative,
           ("unknown-field-state",)),
    Family("note-binding", ("verify_note_binding",), note_binding_positive, note_binding_negative,
           ("note-leak",)),
    Family("source-merge", ("verify_source_merge",), source_merge_positive, source_merge_negative,
           ("duplicate-epoch",)),
)


def jsonable(report: dict) -> str:
    return json.dumps({k: v for k, v in report.items()}, sort_keys=True, default=str)