"""Privacy and portability contract families for the r49h acceptance run (R3, R9, R11).

`projection` — a transferred cause carries explicit field state and the version of every
enumerated table it was validated against; a projection without them is refused, `unknown`
is the mechanism of an imported machinery-induced row only, and a transfer alone cannot
infer it. `note-binding` — the product binds a withheld note's value at capture (a keyed
commitment under a per-row random salt), the default export carries the omission marker
and the binding but never the prose or the opening, an enriched merge fills the stored
marker row by row exactly once, refusing a wrong value, an altered opening, a replaced
binding, a replay under another origin, an absent note and a stored real note before any
write, and the binding of an unbound legacy row is the controlled migration's alone.
`source-merge` — two independently built stores of the same
opening merge in both orders, a replay adds nothing, one source and one epoch survive and
an abandoned epoch is never resurrected.

Every fixture is private (under the run's disposable root) and source-independent: the
expected results are derived here, not read from the code under test. No approval receipt
is ever created. Stdlib, `lib.telemetry.{acceptance,cause,store,tables,portability}` only.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
from pathlib import Path

from lib.telemetry import acceptance
from lib.telemetry.acceptance import ContractError, Family

TABLES_ROOT = Path(__file__).resolve().parent / "tables"
NOTE = "the withheld prose of the fixture cause"


# --- R9: the value binding of a withheld cause note ----------------------------------------

def _cause_row(conn, cause_id: str = "fixture:cause-1") -> dict:
    columns = [d[1] for d in conn.execute("PRAGMA table_info(causes)").fetchall()]
    row = conn.execute("SELECT * FROM causes WHERE cause_id = ?", (cause_id,)).fetchone()
    return dict(zip(columns, row)) if row is not None else {}


def _bound_record(root: Path, name: str) -> "tuple[Path, dict]":
    """(the record path, its stored causes row): the fixture cause is captured with a real
    note through the product's own merge path, so the row — binding, salt and all — is read
    back from the record, never composed here."""
    from lib.telemetry import store

    record = root / f"{name}.sqlite"
    conn = store.open_scratch(record)
    try:
        _seed_cause(conn, "fixture:cause-1", NOTE)
        conn.commit()
        row = _cause_row(conn)
    finally:
        conn.close()
    return record, row


def _rewrite_export(path, note: "str | None" = None, salt: "str | None" = None) -> None:
    """Rewrite the causes row of an export in place: the export as a faulted artifact (a
    leak or an alteration) would read, re-serialized byte-honestly as gzip jsonl."""
    with gzip.open(path, "rt") as handle:
        objects = [json.loads(line) for line in handle if line.strip()]
    for obj in objects[1:]:
        if obj.get("table") == "causes":
            if note is not None:
                obj["row"]["cause_note"] = note
            if salt is not None:
                obj["row"]["note_binding_salt"] = salt
    with gzip.open(path, "wt") as handle:
        for obj in objects:
            handle.write(json.dumps(obj) + "\n")


def _faulted_copy(source: Path, name: str, **change) -> Path:
    out = source.parent / name
    shutil.copy(source, out)
    _rewrite_export(out, **change)
    return out


def _leaks(path) -> list:
    """The causes rows of a default export that carry real prose or a binding opening."""
    from lib.telemetry import portability

    leaks = []
    lines = portability.read_export(path)
    next(lines)
    for line in lines:
        if line["table"] != "causes":
            continue
        row = line["row"]
        if row.get("cause_note") not in (None, portability.OMITTED_NOTE):
            leaks.append(f"real prose {row.get('cause_note')!r}")
        if row.get("note_binding_salt") is not None:
            leaks.append("a binding opening")
    return leaks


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
    """The R9 binding contract through the product's own path: the value is bound at capture
    under a per-row random salt, the default export carries the marker and the binding but
    never the prose or the opening, an enriched merge fills the stored marker row by row
    exactly once, every faulted replay is refused before any write, and the binding of an
    unbound legacy row is the controlled migration's alone."""
    from lib.telemetry import cause, emit, portability, store

    root = Path(spec.root) / "note-binding"
    root.mkdir()
    modes, violations = {}, []

    def refuse(conn, export, expected: str) -> str:
        try:
            portability.merge(conn, export)
        except portability.Refused as err:
            return expected if expected in str(err).lower() else f"refused, but not as {expected!r}: {err}"
        conn.rollback()
        return f"the faulted export was merged: {expected}"

    record, bound = _bound_record(root, "capture")
    _, other = _bound_record(root, "capture-other")
    salt, binding = bound.get("note_binding_salt"), bound.get("note_binding")
    proof = cause.verify_note_binding(bound.get("cause_note"), salt, binding)
    modes["capture"] = {"bound": bool(binding), "proof": proof,
                        "opening_random": salt != other.get("note_binding_salt")}
    if not binding or not salt:
        violations.append("the captured cause row is not bound")
    elif proof is not None:
        violations.append(f"the stored binding does not prove its own note: {proof}")
    elif salt == other.get("note_binding_salt"):
        violations.append("two captures of one note share a salt")

    plain, text = root / "plain.jsonl.gz", root / "text.jsonl.gz"
    portability.export(record, plain)
    portability.export(record, text, with_text=True)
    leaks = _leaks(plain)
    modes["default_export"] = {"leaks": leaks}
    if leaks:
        violations.append(f"the default export leaked: {leaks}")
    carried = None
    lines = portability.read_export(text)
    next(lines)
    for line in lines:
        if line["table"] == "causes":
            carried = line["row"]
    if not carried or carried.get("cause_note") != NOTE or carried.get("note_binding_salt") != salt:
        violations.append(f"the enriched export does not carry the note under its opening: {carried}")

    conn = store.open_scratch(root / "fill.sqlite")
    try:
        portability.merge(conn, plain)
        withheld = _cause_row(conn)
        fill = portability.merge(conn, text)
        filled = _cause_row(conn)
        again = portability.merge(conn, text)
        repeated = _cause_row(conn)
        conn.commit()
    finally:
        conn.close()
    modes["merge_fill"] = {"withheld": withheld.get("cause_note"),
                           "first": fill.get("notes_filled"), "again": again.get("notes_filled")}
    if withheld.get("cause_note") != portability.OMITTED_NOTE or withheld.get("note_binding_salt") is not None:
        violations.append(f"the plain merge did not keep the omission withheld: {withheld}")
    elif fill.get("notes_filled") != 1 or filled.get("cause_note") != NOTE:
        violations.append(f"the enriched merge did not fill the marker exactly once: {fill}")
    elif filled.get("note_binding_salt") != salt:
        violations.append("the filled row does not carry the opening it was filled under")
    elif again.get("notes_filled") != 0 or repeated.get("cause_note") != NOTE:
        violations.append("a repeated enriched merge changed the filled row")

    wrong = _faulted_copy(text, "text-wrong.jsonl.gz", note="a different prose with the same identifiers")
    altered = _faulted_copy(text, "text-altered.jsonl.gz", salt="00" * 32)
    cases = (
        ("wrong_value", (), wrong, "does not prove the stored binding"),
        ("altered_opening", (), altered, "does not prove the stored binding"),
        ("replaced_binding", ("UPDATE causes SET note_binding = ?", ("ee" * 32,)), text,
         "does not prove the stored binding"),
        ("other_origin", None, text, "stored under origin"),
        ("absent_note", ("UPDATE causes SET cause_note = NULL", ()), text, "absent optional note"),
        ("replaced_note", ("UPDATE causes SET cause_note = ?", ("receiver prose",)), text, "never replaced"),
    )
    refusals = {}
    for label, prepare, export, expected in cases:
        conn = store.open_scratch(root / f"refuse-{label}.sqlite")
        try:
            if prepare is None:
                _seed_cause(conn, "fixture:cause-1", NOTE, origin="fixture:receiver")
            else:
                portability.merge(conn, plain)
                if prepare:
                    conn.execute(*prepare)
            refusals[label] = refuse(conn, export, expected)
            conn.commit()
        finally:
            conn.close()
    modes["refusals"] = refusals
    for label, outcome in refusals.items():
        if outcome != dict((l, e) for l, _, _, e in cases)[label]:
            violations.append(f"{label}: {outcome}")

    conn = store.open_scratch(root / "legacy.sqlite")
    try:
        _seed_cause(conn, "fixture:legacy", NOTE)
        conn.execute("UPDATE causes SET note_binding = NULL, note_binding_salt = NULL")
        conn.commit()
        legacy_plain = root / "legacy-plain.jsonl.gz"
        portability.export(root / "legacy.sqlite", legacy_plain)
        exported_binding = None
        lines = portability.read_export(legacy_plain)
        next(lines)
        for line in lines:
            if line["table"] == "causes":
                exported_binding = line["row"].get("note_binding")
        bound_count = store.migrate_note_bindings(conn)
        migrated = _cause_row(conn, "fixture:legacy")
        conn.execute("UPDATE causes SET note_binding = NULL, note_binding_salt = NULL")
        conn.commit()
        os.environ[emit.FAULT_ENV] = "binding_interrupt"
        try:
            store.migrate_note_bindings(conn)
            interrupted = "the interrupted migration returned"
        except OSError:
            interrupted = None
        finally:
            os.environ.pop(emit.FAULT_ENV, None)
        rolled_back = _cause_row(conn, "fixture:legacy")
        conn.commit()
    finally:
        conn.close()
    modes["legacy_export"] = {"binding": exported_binding}
    modes["migration"] = {"bound": bound_count,
                          "proof": cause.verify_note_binding(migrated.get("cause_note"),
                                                              migrated.get("note_binding_salt"),
                                                              migrated.get("note_binding"))}
    modes["migration_interrupt"] = {"raised": interrupted is None,
                                     "rolled_back": not rolled_back.get("note_binding")}
    if exported_binding is not None:
        violations.append("the read-only export generated a binding")
    if bound_count != 1 or not migrated.get("note_binding") or modes["migration"]["proof"] is not None:
        violations.append(f"the migration did not bind the unbound row: {modes['migration']}")
    if interrupted is not None or rolled_back.get("note_binding"):
        violations.append("the interrupted binding migration left a written row")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def note_binding_negative(spec, fault: str) -> dict:
    """`note-leak`: the same withholding boundary over a default export whose causes row was
    made to carry real prose — the leak the contract exists to prevent must be named."""
    if fault != "note-leak":
        raise ContractError(f"the note-binding family knows no fault {fault!r}")
    from lib.telemetry import portability

    root = Path(spec.root) / "note-binding-fault"
    root.mkdir()
    record, _ = _bound_record(root, "capture")
    leaked = root / "leaked.jsonl.gz"
    portability.export(record, leaked)
    _rewrite_export(leaked, note=NOTE)
    rejected = [f"note-leak: the default export carried {leak}" for leak in _leaks(leaked)]
    return {"rejected": rejected, "fault": fault}


# --- family: source merge ------------------------------------------------------------------

def _merge_stores(root: Path, enriched_first: bool) -> dict:
    """Two private stores of one opening merged both ways. Store A is built from the
    fixture export, B from the same export enriched with its own session row, then each
    merges the other in one order here; the replay merges A's export again."""
    from lib.telemetry import portability, store

    root.mkdir(parents=True, exist_ok=True)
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
    root.mkdir()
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