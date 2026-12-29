"""Privacy and portability contract families for the r49h acceptance run (R3, R9, R11).

`projection` — the R3 rules at creation (the order's eleven categories, the note rules
including the refusal of an omission marker, the boolean, the registry mechanism and its
derived place, the fixture-only unknown), the R12 version record across a retirement, and
the R9 validation of a transferred cause. `note-binding` — the product binds a withheld
note's value at capture (a keyed commitment under a per-row random salt), the default
export carries the omission marker and the binding but never the prose or the opening, an
enriched merge fills the stored marker row by row exactly once, refusing a wrong value, an
altered opening, a replaced binding, a replay under another origin, an absent note, a
stored real note and a first delivery of text without a proving opening before any write,
leaving the note withheld under a redacted relay or an unavailable opening, and the binding
of an unbound legacy row is the controlled migration's alone.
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


_EXPORT_ALIASES = {"note": "cause_note", "salt": "note_binding_salt"}


def _rewrite_export(path, drop: tuple = (), **columns) -> None:
    """Rewrite the causes row of an export in place: `columns` replaces a column (`note` and
    `salt` stand for the note and its opening), `drop` removes columns. The export as a
    faulted artifact (a leak or an alteration) is re-serialized byte-honestly as gzip jsonl."""
    with gzip.open(path, "rt") as handle:
        objects = [json.loads(line) for line in handle if line.strip()]
    for obj in objects[1:]:
        if obj.get("table") == "causes":
            for column in drop:
                obj["row"].pop(column, None)
            for name, value in columns.items():
                obj["row"][_EXPORT_ALIASES.get(name, name)] = value
    with gzip.open(path, "wt") as handle:
        for obj in objects:
            handle.write(json.dumps(obj) + "\n")


def _faulted_copy(source: Path, name: str, **change) -> Path:
    out = source.parent / name
    shutil.copy(source, out)
    _rewrite_export(out, **change)
    return out


def _merge_altered(source: Path, label: str, **change) -> dict:
    """Merge one altered copy of the exported cause into an empty private record. Returns the
    merge's outcome: `refused` names the refusal, `crashed` a failure that is no refusal."""
    from lib.telemetry import portability, store

    export = _faulted_copy(source, f"{label}.jsonl.gz", **change)
    conn = store.open_scratch(source.parent / f"{label}.sqlite")
    try:
        outcome = portability.merge(conn, export)
        rows = conn.execute("SELECT cause_category, machinery_induced, mechanism, functional_place "
                            "FROM causes").fetchall()
        conn.commit()
        return {"merged": outcome.get("added"), "causes": [list(row) for row in rows]}
    except portability.Refused as err:
        return {"refused": str(err)}
    except Exception as err:
        return {"crashed": f"{type(err).__name__}: {err}"}
    finally:
        conn.close()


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

# The cause categories the order names (R3); the table under test must hold exactly these.
R3_CATEGORIES = frozenset({
    "review_budget_gate_friction", "check_authoring_defect", "flaky_or_loaded_verify",
    "effort_trigger_overrun", "implementation_defect", "wrong_premise_environment",
    "trunk_drift_landing", "spec_shift_or_underspecified", "parent_norm_defect",
    "dispatch_or_procedure_precondition", "other"})
_VERSION_COLUMNS = {"cause_category_table_version": "categories", "mechanism_table_version": "registry",
                    "functional_place_table_version": "places"}


def _private_tables(root: Path) -> Path:
    """A private data root holding a copy of the versioned tables and their version history.
    A family that retires a member works there, so the repository's own tables stay as they are."""
    (root / "tables").mkdir(parents=True)
    for table in sorted(TABLES_ROOT.iterdir()):
        shutil.copy(table, root / "tables" / table.name)
    shutil.copy(TABLES_ROOT.parent / "tables.snapshot.json", root / "tables.snapshot.json")
    return root


def _source_export(root: Path) -> Path:
    """An export of one private record holding one cause captured with a real note."""
    from lib.telemetry import portability

    root.mkdir(parents=True)
    record, _ = _bound_record(root, "source")
    source = root / "source.jsonl.gz"
    portability.export(record, source)
    return source


def projection_positive(spec) -> dict:
    """The R3 rules at creation, the R12 version record across a retirement and the R9
    validation of a transferred cause. Every expected result below is the one the order's
    text states, read before the product is called."""
    from lib.telemetry import cause, tables

    root = _private_tables(Path(spec.root) / "projection")
    modes, violations = {}, []

    def create(label: str, fields: dict, must_store: bool, **options) -> None:
        stored, refused = cause.complete_cause(fields, root=root, **options)
        modes[label] = {"stored": bool(stored), "refused": refused}
        if must_store and stored is None:
            violations.append(f"{label}: a valid cause was refused: {refused}")
        if not must_store and stored is not None:
            violations.append(f"{label}: a cause the order refuses was accepted")

    plain = {"cause_category": "implementation_defect", "machinery_induced": False,
             "mechanism": "none", "functional_place": "execution", "cause_note": None}
    live = {m.name for m in tables.load("categories", root).members.values() if m.retired_since is None}
    modes["baseline_categories"] = {"live": sorted(live), "named_by_the_order": sorted(R3_CATEGORIES)}
    if live != R3_CATEGORIES:
        violations.append("the live cause categories are not the eleven the order names")

    create("non_induced_cause", plain, True)
    create("other_without_note", {**plain, "cause_category": "other"}, False)
    create("other_with_blank_note", {**plain, "cause_category": "other", "cause_note": "  "}, False)
    create("other_with_note", {**plain, "cause_category": "other", "cause_note": "a gap in the vocabulary"}, True)
    for category in ("other", "implementation_defect"):
        create(f"note_is_omission_marker:{category}", {**plain, "cause_category": category,
                                                      "cause_note": cause.OMITTED_NOTE}, False)
    create("machinery_is_text", {**plain, "machinery_induced": "true"}, False)
    create("non_induced_with_registry_mechanism", {**plain, "mechanism": _a_registry_mechanism(root)}, False)
    create("induced_without_mechanism", {**plain, "cause_category": "review_budget_gate_friction",
                                         "machinery_induced": True, "mechanism": None, "functional_place": None}, False)
    mechanism = _a_registry_mechanism(root)
    registry_place = cause.registry_place(mechanism, root)
    induced = {**plain, "cause_category": "review_budget_gate_friction", "machinery_induced": True,
               "mechanism": mechanism}
    create("induced_place_derived", {**induced, "functional_place": None}, True)
    modes["induced_place_derived"]["registry_place"] = registry_place
    create("induced_with_conflicting_place", {**induced, "functional_place": _another_place(root, registry_place)},
           False)
    create("induced_with_place_none", {**induced, "functional_place": "none"}, False)
    fixture_unknown = {**plain, "cause_category": "spec_shift_or_underspecified", "machinery_induced": True,
                       "mechanism": "unknown"}
    create("fixture_unknown", {**fixture_unknown, "functional_place": "order_agreement"}, True, imported=True)
    create("live_unknown", {**fixture_unknown, "functional_place": "order_agreement"}, False)

    stored, _ = cause.complete_cause(plain, root=root)
    stored = stored or {}
    for column, table in _VERSION_COLUMNS.items():
        if stored.get(column) != tables.load(table, root).version:
            violations.append(f"the stored cause's {column} is not the {table} version it was validated against")
    retired = tables.retire_member("places", "execution", root=root)
    _, new_row = cause.complete_cause(plain, root=root)
    modes["retirement"] = {
        "version": retired,
        # A row written under the earlier table keeps its value and its version.
        "earlier_row_resolves": tables.resolves("places", stored.get("functional_place"), root=root)
        and tables.known_version("places", stored.get("functional_place_table_version"), root=root),
        "new_row_refused": new_row}
    if not modes["retirement"]["earlier_row_resolves"]:
        violations.append("a row written under an earlier table stopped resolving once a member was retired")
    if not new_row:
        violations.append("a new critique named a retired place and was accepted")

    source = _source_export(Path(spec.root) / "projection-transfer")

    def transferred(label: str, must_refuse: bool, **change) -> None:
        outcome = _merge_altered(source, label, **change)
        modes[f"transfer:{label}"] = outcome
        if must_refuse != ("refused" in outcome):
            violations.append(f"transfer:{label}: {'accepted' if must_refuse else 'refused'} against the order")

    transferred("intact", False)
    transferred("unknown_category", True, cause_category="no_such_category")
    transferred("unknown_mechanism_outside_the_fixture", True, mechanism="unknown")
    transferred("induced_without_registry_mechanism", True, machinery_induced=1, mechanism="none")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def _a_registry_mechanism(root: Path) -> str:
    from lib.telemetry import tables

    return sorted(name for name, member in tables.load("registry", root).members.items()
                  if member.retired_since is None)[0]


def _another_place(root: Path, place: "str | None") -> str:
    from lib.telemetry import tables

    return sorted(name for name, member in tables.load("places", root).members.items()
                  if member.retired_since is None and name != place)[0]


def projection_negative(spec, fault: str) -> dict:
    """`unknown-field-state`: the same merge over an export whose cause lost the table version
    of one enumerated field. The field's state is then unknown and the transfer must be
    refused, naming that version, before any write."""
    if fault != "unknown-field-state":
        raise ContractError(f"the projection family knows no fault {fault!r}")

    source = _source_export(Path(spec.root) / "projection-fault")
    outcome = _merge_altered(source, "stripped", drop=("mechanism_table_version",))
    reason = outcome.get("refused")
    if reason and "mechanism_table_version" in reason:
        return {"rejected": [f"unknown-field-state: {reason}"], "fault": fault}
    return {"rejected": [], "fault": fault,
            "escaped": f"the transfer of a cause without its mechanism version was not refused: {outcome}"}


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

    after_fill = root / "after-fill.jsonl.gz"
    portability.export(root / "fill.sqlite", after_fill)
    modes["default_export_after_fill"] = {"leaks": _leaks(after_fill)}
    if _leaks(after_fill):
        violations.append(f"the default export leaked after an enriched import: {_leaks(after_fill)}")

    # A record that holds the omission only: a redacted relay and a text without its opening
    # change nothing, and the note can still be filled later by a valid opening.
    relay = _faulted_copy(text, "text-without-opening.jsonl.gz", drop=("note_binding_salt",))
    for label, export in (("redacted_relay", plain), ("unavailable_opening", relay)):
        conn = store.open_scratch(root / f"relay-{label}.sqlite")
        try:
            portability.merge(conn, plain)
            offered = portability.merge(conn, export)
            row = _cause_row(conn)
            later = portability.merge(conn, text)
            conn.commit()
        finally:
            conn.close()
        modes[label] = {"note": row.get("cause_note"), "filled": offered.get("notes_filled"),
                        "filled_later_by_a_valid_opening": later.get("notes_filled")}
        if row.get("cause_note") != portability.OMITTED_NOTE or offered.get("notes_filled"):
            violations.append(f"{label}: a relay without proof changed the withheld note: {modes[label]}")
        if later.get("notes_filled") != 1:
            violations.append(f"{label}: a valid opening no longer fills the withheld note afterwards")

    # A record that holds nothing yet (a first delivery): text is stored only with an
    # opening that proves its own binding.
    refusals = {}
    first = (
        ("first_delivery_with_text_and_opening", {}, False),
        ("first_delivery_with_text_without_opening", {"drop": ("note_binding_salt",)}, True),
        ("first_delivery_with_text_under_another_opening", {"salt": "00" * 32}, True),
    )
    for label, change, must_refuse in first:
        export = text if not change else _faulted_copy(text, f"{label}.jsonl.gz", **change)
        conn = store.open_scratch(root / f"{label}.sqlite")
        try:
            if must_refuse:
                refusals[label] = refuse(conn, export, "its own note")
            else:
                portability.merge(conn, export)
                row = _cause_row(conn)
                conn.commit()
                refusals[label] = ("stored" if row.get("cause_note") == NOTE
                                   else f"the text was not stored: {row.get('cause_note')!r}")
        finally:
            conn.close()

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
    expected = {label: reason for label, _, _, reason in cases}
    expected.update({label: "stored" for label, _, refuses in first if not refuses})
    expected.update({label: "its own note" for label, _, refuses in first if refuses})
    for label, outcome in refusals.items():
        if outcome != expected[label]:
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