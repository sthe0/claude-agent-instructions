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
`source-merge` — the reconstruction and the live
record of one opening, merged in both orders and replayed through the product's merge, end
in the state an oracle names: one task row with the epoch of the opening event, ended as the
live record saw it whatever the order or the time of the exports, no row left without its
task, each row of either record once and the token total as their sum. The product's merge
refuses an opening counted under two tasks.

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

from lib import time_profile
from lib.telemetry import acceptance, cause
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
    `salt` stand for the note and its opening; `line_origin` the origin the line names, which
    a causes line states beside its row), `drop` removes columns. The export as a
    faulted artifact (a leak or an alteration) is re-serialized byte-honestly as gzip jsonl."""
    with gzip.open(path, "rt") as handle:
        objects = [json.loads(line) for line in handle if line.strip()]
    for obj in objects[1:]:
        if obj.get("table") == "causes":
            for column in drop:
                obj["row"].pop(column, None)
            for name, value in columns.items():
                if name == "line_origin":
                    obj["origin"] = value
                else:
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
    merge's outcome: `refused` names the refusal. A failure that is no refusal leaves the
    family nothing to judge with: it is a missing input of the mode, never an acceptance."""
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
        raise ContractError(f"the merge of {label} failed without refusing: {type(err).__name__}: {err}")
    finally:
        conn.close()


def _leaks(path) -> list:
    """What a default export carries though a transfer that did not opt in to text withholds
    it: read again over every line, every column and the payload of an event, as the
    transfer's reader sees them (lib/telemetry/portability.py, _note_leaked). A causes row
    names the leak: real prose in the place of its note, or the opening of a binding."""
    from lib.telemetry import cause, portability, tables

    leaks = []
    lines = portability.read_export(path)
    next(lines)
    history = tables.snapshot()
    for line in lines:
        table, row = line["table"], line["row"]
        if not portability._note_leaked(table, row, history):
            continue
        prose = (table == "causes" and isinstance(row.get("cause_note"), str)
                 and not cause.is_omitted(row["cause_note"]))
        opening = table == "causes" and row.get("note_binding_salt") is not None
        if prose:
            leaks.append(f"real prose {row.get('cause_note')!r}")
        if opening:
            leaks.append("a binding opening")
        if not prose and not opening:
            leaks.append(f"a {table} row carries what a default export withholds")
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
    origin, cause_id = bound.get("origin"), "fixture:cause-1"
    proof = cause.verify_note_binding(bound.get("cause_note"), salt, binding, origin, cause_id)
    # The opening proves the note for one field of one row under one origin alone: offered as
    # the note of another row, or under another origin, it proves nothing.
    elsewhere = {
        label: cause.verify_note_binding(bound.get("cause_note"), salt, binding, *domain) is None
        for label, domain in (("another_row", (origin, "fixture:cause-2")),
                              ("another_origin", ("fixture:another-origin", cause_id)))}
    modes["capture"] = {"bound": bool(binding), "proof": proof, "proves_elsewhere": elsewhere,
                        "opening_random": salt != other.get("note_binding_salt")}
    if not binding or not salt:
        violations.append("the captured cause row is not bound")
    elif proof is not None:
        violations.append(f"the stored binding does not prove its own note: {proof}")
    elif any(elsewhere.values()):
        violations.append(f"the opening of the captured note proves it for another row or origin: {elsewhere}")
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
    # opening that proves its own binding for the field of that row under the origin the
    # line names.
    # Each refusal names its own reason: an opening that is absent proves nothing, and an
    # opening that proves another value proves nothing for this text.
    refusals = {}
    unproven = "offers text that no opening proves"
    first = (
        ("first_delivery_with_text_and_opening", {}, None),
        ("first_delivery_with_text_without_opening", {"drop": ("note_binding_salt",)},
         f"{unproven}: the binding proof is missing"),
        ("first_delivery_with_text_under_another_opening", {"salt": "00" * 32},
         f"{unproven}: the bound value differs"),
        ("first_delivery_with_text_of_another_row", {"cause_id": "fixture:cause-2"},
         f"{unproven}: the bound value differs"),
        ("first_delivery_with_text_under_another_origin",
         {"origin": "fixture:another-origin", "line_origin": "fixture:another-origin"},
         f"{unproven}: the bound value differs"),
    )
    for label, change, refusal in first:
        export = text if not change else _faulted_copy(text, f"{label}.jsonl.gz", **change)
        conn = store.open_scratch(root / f"{label}.sqlite")
        try:
            if refusal:
                refusals[label] = refuse(conn, export, refusal)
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
        # A stored omission filed under another origin than the one that bound its note: the
        # opening made for the original origin proves nothing there, though the line names the
        # origin the row now stands under.
        ("relocated_row", ("UPDATE causes SET origin = ?", ("fixture:elsewhere",)),
         _faulted_copy(text, "text-relocated.jsonl.gz", origin="fixture:elsewhere",
                       line_origin="fixture:elsewhere"), "does not prove the stored binding"),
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
    expected.update({label: "stored" for label, _, refusal in first if not refusal})
    expected.update({label: refusal for label, _, refusal in first if refusal})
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
                                                              migrated.get("note_binding"),
                                                              migrated.get("origin"), "fixture:legacy"),
                          "proves_under_another_origin": cause.verify_note_binding(
                              migrated.get("cause_note"), migrated.get("note_binding_salt"),
                              migrated.get("note_binding"), "fixture:another-origin", "fixture:legacy") is None}
    modes["migration_interrupt"] = {"raised": interrupted is None,
                                     "rolled_back": not rolled_back.get("note_binding")}
    if exported_binding is not None:
        violations.append("the read-only export generated a binding")
    if (bound_count != 1 or not migrated.get("note_binding") or modes["migration"]["proof"] is not None
            or modes["migration"]["proves_under_another_origin"]):
        violations.append(f"the migration did not bind the unbound row to its own row and origin: "
                          f"{modes['migration']}")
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

# One opening as two sources of one machine hold it. The epoch is the id of the opening event,
# and every row of the opening names the one origin the record was opened under.
_TASK, _OTHER_TASK, _EPOCH = "fixture:task", "fixture:other-task", "fixture:opening-event"
_OTHER_OPENING, _SHARED_MESSAGE = "fixture:another-opening-event", "fixture:message-shared"
_SESSION, _CHILD, _RECONSTRUCTED_CHILD = "fixture:session", "fixture:child", "fixture:reconstructed-child"
_T0, _T1, _T2, _T3 = ("2026-03-01T10:00:00.000000+00:00", "2026-03-02T10:00:00.000000+00:00",
                      "2026-03-03T10:00:00.000000+00:00", "2026-03-04T10:00:00.000000+00:00")
# The session's command events of each source: (time, the node the command left the session in).
# The reconstruction files older events without a node; the live record files two, twenty and
# ten minutes before the ending, in execution and then in verification.
_T_COMMANDS = {"reconstruction": (_T0, _T0), "live": (_T1.replace("T10:00", "T09:40"),
                                                      _T1.replace("T10:00", "T09:50"))}
_LIVE_NODES = ("EXECUTING", "VERIFYING")
_WINDOW = (_T1.replace("T10:00", "T09:30"), _T1)
# Each source's record of the run that wrote it: (the time the run ended, its duration in seconds).
_T_RUN = {"reconstruction": _T1.replace("T10:00", "T09:00"), "live": _T1}
_RUN_DURATION = {"reconstruction": 0.75, "live": 1.5}

# What the two sources merged must hold, stated here from the rows the two sources are given
# and the contract of the merge: the ending one source saw, every row of either source once
# (the message both sources hold once), the token total as their sum over the messages, each
# run of an import with the time bounds it was written with and the latest complete run
# still the live record's whatever the order of the imports, and the session's time by phase
# over _WINDOW as the live events alone place it (the product reads the points of a session
# from its live events when it has any): ten minutes each.
_SOURCE_ORACLE = {
    "tasks": [("<origin>", _TASK, _EPOCH, "abandoned", _T1)],
    "unattached": [],
    "sessions": sorted([(_CHILD, _SESSION, "<origin>"), (_RECONSTRUCTED_CHILD, _SESSION, "<origin>"),
                        (_SESSION, "None", "<origin>")]),
    "events": sorted(
        [("fixture:live-1", "live", "command"), ("fixture:live-2", "live", "command"),
         ("fixture:reconstruction-1", "imported", "command"), ("fixture:reconstruction-2", "imported", "command"),
         ("fixture:run-live", "live", "import.run"), ("fixture:run-reconstruction", "live", "import.run")]),
    "tokens": [("fixture:message-live", "5"), ("fixture:message-reconstruction", "3"),
               (_SHARED_MESSAGE, "4")],
    "token_total": 12,
    "imports": [("fixture:run-live", _T_RUN["live"], "1.5"),
                ("fixture:run-reconstruction", _T_RUN["reconstruction"], "0.75")],
    "latest_import": _T1,
    "phases": {"execution": 600000, "verification": 600000},
    "links": [("<origin>", _TASK, _EPOCH)],
    "judges": [("fixture:judge-1", _EPOCH)],
    "losses": [("partial_session_before_first_live_event", "7"), ("torn_event", "2")],
    "versions": [("h1",), ("h2",)],
    "causes": [("fixture:cause-1", cause.OMITTED_NOTE)],
    "watermark": [("<origin>", _T2)],
}


def _source_record(path: Path, origin: "Path | None", live: bool, task_id: str = _TASK,
                   child_epoch: str = _EPOCH, doubled: bool = False) -> None:
    """A record holding one source of the opening, its rows written by the row path the
    product's import writes by. `live`: the record the sync files from the session's live
    events; it alone saw the epoch end, and holds a judge row and the link of a child
    session. Otherwise the record rebuilt from events the importer files; it alone holds a
    token row of its own and the link of a second child session. Both hold the opening with
    the session's link to it, two of the session's events as their source files them, a
    token row of their own and the one message both sources hold, one loss marker, one version of
    the Core the machine stood at, and the record of the run that wrote them. `origin`: the
    record of the origin this record shares; the product leaves a record's origin side file in
    place when it rebuilds the record (store.move_record_aside), so the copy of that file
    beside the new record is how it is opened under the same origin. `task_id`: the task the
    opening is filed under. `child_epoch`: the opening the child is linked to.
    `doubled`: the reconstruction files the message both sources hold a second time under
    another id, in place of the message only it held."""
    from lib.telemetry import portability, store, tables

    if origin is not None:
        shutil.copyfile(origin.with_name(origin.name + ".origin"), path.with_name(path.name + ".origin"))
    source = "live" if live else "reconstruction"
    conn = store.open_scratch(path)
    try:
        owner = store.record_origin(conn)
        key = {"task_origin": owner, "task_id": task_id, "task_epoch": _EPOCH}
        ending = {"status": "abandoned", "ended_at": _T1} if live else {"status": "open"}
        loss_mode, count = (("partial_session_before_first_live_event", 7) if live else ("torn_event", 2))
        own_message = ({"message_id": "fixture:message-live", "session_id": _SESSION, **key, "input_tokens": 5}
                       if live else None if doubled else
                       {"message_id": "fixture:message-reconstruction", "session_id": _SESSION, **key,
                        "input_tokens": 3})
        rows = {
            "tasks": [{"origin": owner, "task_id": task_id, "epoch": _EPOCH, "synthetic": 0,
                       "opened_at": _T0, **ending}],
            "sessions": [{"session_id": _SESSION, "origin": owner, **key, "started_at": _T0},
                         {"session_id": _CHILD, "origin": owner, "parent_session": _SESSION,
                          **{**key, "task_epoch": child_epoch}, "depth": 1}]
                        + ([] if live else [{"session_id": _RECONSTRUCTED_CHILD, "origin": owner,
                                             "parent_session": _SESSION, **key, "depth": 1}]),
            "events": [{"event_id": f"fixture:{source}-{n}", "session_id": _SESSION, "kind": "command",
                        "provenance": "live" if live else "imported", "time": moment,
                        "fields": json.dumps({"task_epoch": _EPOCH,
                                              **({"node_after": node} if live else {})})}
                       for n, (moment, node) in enumerate(zip(_T_COMMANDS[source], _LIVE_NODES),
                                                          start=1)]
                       + [{"event_id": f"fixture:run-{source}", "session_id": "fixture:importer",
                           "kind": "import.run", "source_key": f"fixture:source-{source}",
                           "provenance": "live", "time": _T_RUN[source],
                           "fields": json.dumps({"source_key": f"fixture:source-{source}",
                                                  "rows_added": 1, "errors": 0, "malformed_lines": 0,
                                                  "complete": 1, "duration_s": _RUN_DURATION[source],
                                                  "origin": owner})}],
            "token_usage": ([own_message] if own_message else [])
                           + [{"message_id": "fixture:message-filed-again" if doubled else _SHARED_MESSAGE,
                               "session_id": _SESSION, **key, "input_tokens": 4}],
            "judge_usage": [{"usage_id": "fixture:judge-1", "session_id": _CHILD, "judge": "thinker",
                             "has_usage": 1, "input_tokens": 11, **key}] if live else [],
            "losses": [{"session_id": _SESSION, "loss_mode": loss_mode, "count": count,
                        "loss_mode_table_version": tables.load("loss_modes").version}],
            "standing_surface": [{"origin": owner, "core_head": "h2" if live else "h1", "bytes": 1,
                                  "static_bytes": 1, "hook_bytes": 1, "session_id": _SESSION}],
        }
        if not live:
            _seed_cause(conn, "fixture:cause-1", NOTE, origin=owner)
        for table, table_rows in rows.items():
            if table_rows:
                store.merge_rows(conn, table, table_rows, portability.MERGE_KEYS[table], "ignore")
        conn.commit()
    finally:
        conn.close()


def _two_sources(root: Path, **altered) -> dict:
    """The reconstruction and the live record of one origin, each exported as the product
    exports a record. The reconstruction is exported after the live record although its
    events are the older ones: by the time of its export alone, a merge takes its open
    epoch for the newer state. `child_epoch` and `doubled` alter the sources as a fault
    mode needs (_source_record); the opening the child is linked to is altered in both, as a
    row both sources hold ends in the record as the source of the later export gives it."""
    from lib.telemetry import portability

    root.mkdir()
    reconstruction, live = root / "reconstruction.sqlite", root / "live.sqlite"
    _source_record(reconstruction, None, live=False, doubled=altered.get("doubled", False),
                   child_epoch=altered.get("child_epoch", _EPOCH))
    _source_record(live, reconstruction, live=True, child_epoch=altered.get("child_epoch", _EPOCH))
    exports = {}
    for record, taken_at in ((live, _T1), (reconstruction, _T2)):
        exports[record.stem] = record.with_name(f"{record.stem}.jsonl.gz")
        portability.export(record, exports[record.stem], taken_at=taken_at)
    return {**exports, "origin": (root / "reconstruction.sqlite.origin").read_text(encoding="ascii").strip()}


def _merged_state(conn, origin: str) -> dict:
    """The facts of a merged record the contract names, read by plain SQL, with the record's
    origin written as <origin> so that records of other origins compare alike."""
    from lib.telemetry import portability, store

    def rows(sql: str) -> list:
        return sorted(tuple(str(value).replace(origin, "<origin>") for value in row) for row in conn.execute(sql))

    links = sorted({key for table in portability.MERGE_KEYS if "task_origin" in store.table_columns(conn, table)
                    for key in rows(f"SELECT DISTINCT task_origin, task_id, task_epoch FROM {table} "
                                   "WHERE task_origin IS NOT NULL")})
    held = {task[:3] for task in rows("SELECT origin, task_id, epoch FROM tasks")}
    return {
        "tasks": rows("SELECT origin, task_id, epoch, status, ended_at FROM tasks"),
        "links": links,
        "unattached": sorted(set(links) - held),
        "sessions": rows("SELECT session_id, parent_session, origin FROM sessions"),
        "events": rows("SELECT event_id, provenance, kind FROM events"),
        "tokens": rows("SELECT message_id, input_tokens FROM token_usage"),
        "token_total": conn.execute("SELECT COALESCE(SUM(input_tokens), 0) FROM token_usage").fetchone()[0],
        "imports": rows("SELECT event_id, time, json_extract(fields, '$.duration_s') FROM events "
                        "WHERE kind = 'import.run'"),
        "latest_import": conn.execute(
            "SELECT MAX(time) FROM events WHERE kind = 'import.run' "
            "AND json_extract(fields, '$.complete') = 1 AND json_extract(fields, '$.origin') = ?",
            (origin,)).fetchone()[0],
        "phases": acceptance.load_script("telemetry-compare").record_phase_ms(
            conn, _SESSION, [time_profile.epoch_or_iso_ms(moment) for moment in _WINDOW]),
        "judges": rows("SELECT usage_id, task_epoch FROM judge_usage"),
        "losses": rows("SELECT loss_mode, count FROM losses"),
        "versions": rows("SELECT core_head FROM standing_surface"),
        "causes": rows("SELECT cause_id, cause_note FROM causes"),
        "watermark": rows("SELECT origin, taken_at FROM merge_state"),
        # A merge that ended holds nothing for undo and leaves no end mark.
        "held_for_undo": rows("SELECT step, table_name, key, old_row FROM merge_undo "
                              "ORDER BY step, table_name, key"),
        "merge_mark": rows("SELECT id FROM merge_done"),
        "rows": store.table_counts(conn, [t for t in portability.MERGE_KEYS if t in store.table_names(conn)]),
    }


def _merge_into(destination: Path, order: tuple, origin: str) -> "tuple[list, list]":
    """(what each import returned, the record's state after each commit) for the imports of
    `order` into a fresh destination."""
    from lib.telemetry import portability, store

    conn = store.open_scratch(destination)
    try:
        imports, states = [], []
        for export in order:
            imports.append(portability.merge(conn, export))
            conn.commit()
            states.append(_merged_state(conn, origin))
    finally:
        conn.close()
    return imports, states


_ORDERS = {"reconstruction_first": ("reconstruction", "live"), "live_first": ("live", "reconstruction")}


def _merged(sources: dict) -> dict:
    """For each order of the imports of the two sources into a fresh destination, the first
    export imported once more after them: what each import returned, the record's state after
    each commit, and the oracle facts the final state differs in."""
    out = {}
    for label, order in _ORDERS.items():
        imports, states = _merge_into(sources[order[0]].parent / f"merged-{label}.sqlite",
                                      tuple(sources[name] for name in order) + (sources[order[0]],),
                                      sources["origin"])
        final = {name: fact for name, fact in states[-1].items() if name in _SOURCE_ORACLE}
        out[label] = {"imports": imports, "states": states, "final": final,
                      "differing": sorted(name for name, fact in _SOURCE_ORACLE.items()
                                          if final[name] != fact)}
    return out


def source_merge_positive(spec) -> dict:
    """The two sources of one opening, each merged into a fresh destination in one order and
    then replayed, end in the state _SOURCE_ORACLE names. The epoch is one task row of one
    origin, ended by the ending the live record saw whatever the order and the time of the
    exports; no row's task link points at a task the record does not hold; each row of either
    source stands once and the token total is their sum; each import's run is kept with the time
    bounds it was written with; the session's time by phase is what the live events place; a
    default export carries no prose."""
    sources = _two_sources(Path(spec.root) / "source-merge")
    modes, violations, finals = {}, [], {}
    for label, merged in _merged(sources).items():
        epoch_at_each_commit = [state["tasks"][0][3] if state["tasks"] else None for state in merged["states"]]
        modes[label] = {"differing": merged["differing"], "epoch_at_each_commit": epoch_at_each_commit,
                        "replay_added": merged["imports"][-1]["added"]}
        finals[label] = merged["final"]
        if merged["differing"]:
            violations.append(f"{label}: the merged record differs from the oracle in "
                              f"{merged['differing']}")
        if "abandoned" not in epoch_at_each_commit or \
                "open" in epoch_at_each_commit[epoch_at_each_commit.index("abandoned"):]:
            violations.append(f"{label}: the epoch is open at a commit that follows its ending, "
                              f"or never ends: {epoch_at_each_commit}")
        if merged["imports"][-1]["added"]:
            violations.append(f"{label}: the replay added rows: {merged['imports'][-1]['added']}")
    if finals["reconstruction_first"] != finals["live_first"]:
        violations.append("the two orders of the imports end in different records")
    leaks = _leaks(sources["reconstruction"]) + _leaks(sources["live"])
    if leaks:
        violations.append(f"a default export carried {leaks[0]}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


# The altered sources of the two faults read in the merged record, and the oracle facts the
# altered merge is wrong in, and those alone.
_ALTERED = {
    "orphaned-child": ({"child_epoch": _OTHER_OPENING}, ["links", "unattached"]),
    "double-counted-total": ({"doubled": True}, ["token_total", "tokens"]),
}


def _duplicate_epoch(root: Path) -> dict:
    """`duplicate-epoch`: the id of the opening event is put under a second task row, in a
    record that also holds the opening and in one that holds it in the opening's place
    alone. The product's merge must refuse both records' exports by its own rule and write
    nothing; which of two tasks an epoch names would otherwise be anyone's guess."""
    from lib.telemetry import portability, store

    root.mkdir()
    sources = _two_sources(root / "sources")
    doubled = root / "doubled.sqlite"
    _source_record(doubled, root / "sources" / "reconstruction.sqlite", live=True)
    conn = store.open_for_merge(doubled)
    try:
        store.merge_rows(conn, "tasks", [{"origin": sources["origin"], "task_id": _OTHER_TASK,
                                          "epoch": _EPOCH, "status": "open", "synthetic": 0}],
                         portability.MERGE_KEYS["tasks"], "ignore")
        conn.commit()
    finally:
        conn.close()
    misfiled = root / "misfiled.sqlite"
    _source_record(misfiled, root / "sources" / "reconstruction.sqlite", live=True, task_id=_OTHER_TASK)
    forms = {}
    for record, held in ((doubled, ()), (misfiled, (sources["reconstruction"],))):
        export = record.with_name(f"{record.stem}.jsonl.gz")
        portability.export(record, export, taken_at=_T3)
        conn = store.open_scratch(root / f"{record.stem}-destination.sqlite")
        try:
            for earlier in held:
                portability.merge(conn, earlier)
            conn.commit()
            before = _merged_state(conn, sources["origin"])
            try:
                portability.merge(conn, export)
                outcome = "the merge accepted the export"
            except portability.Refused as err:
                outcome = str(err)
            conn.commit()
            forms[record.stem] = {"outcome": outcome,
                                  "written": _merged_state(conn, sources["origin"]) != before}
        finally:
            conn.close()
    return forms


def source_merge_negative(spec, fault: str) -> dict:
    """`duplicate-epoch` (see _duplicate_epoch). `orphaned-child`: the live record's child is
    linked to another opening than the one its session and task name, so the merged record
    holds a child whose link names no task. `double-counted-total`: the reconstruction files
    the message both sources hold a second time under another id, so the merged record counts
    that message twice. For each altered source the reading of the positive mode must find the
    record wrong in the named facts and in no other, in both orders of the imports: the
    number of rows in each table is then what the sound merge holds, so a reading of the
    counts of the rows alone would pass both records."""
    if fault == "duplicate-epoch":
        forms = _duplicate_epoch(Path(spec.root) / f"source-merge-{fault}")
        rejected = [f"duplicate-epoch: the merge refused the opening under two tasks ({name}): "
                    f"{form['outcome']}"
                    for name, form in forms.items()
                    if "one opening is one epoch" in form["outcome"] and not form["written"]]
        return {"rejected": rejected if len(rejected) == len(forms) else [], "forms": forms, "fault": fault}
    if fault not in _ALTERED:
        raise ContractError(f"the source-merge family knows no fault {fault!r}")
    alteration, expected = _ALTERED[fault]
    forms = {label: {"differing": outcome["differing"], "rows": outcome["states"][-1]["rows"]}
             for label, outcome in _merged(_two_sources(Path(spec.root) / f"source-merge-{fault}",
                                                        **alteration)).items()}
    rejected = [f"{fault} ({label}): the merged record is wrong in {expected} and in no other oracle "
                f"fact" for label, form in forms.items() if form["differing"] == expected]
    return {"rejected": rejected if len(rejected) == len(forms) else [], "forms": forms, "fault": fault}


FAMILIES = (
    Family("projection", ("verify_projection",), projection_positive, projection_negative,
           ("unknown-field-state",),
           entries=("lib.telemetry.cause.complete_cause", "lib.telemetry.cause.registry_place",
                    "lib.telemetry.portability.merge")),
    Family("note-binding", ("verify_note_binding",), note_binding_positive, note_binding_negative,
           ("note-leak",),
           entries=("lib.telemetry.cause.verify_note_binding", "lib.telemetry.portability.export",
                    "lib.telemetry.portability.merge", "lib.telemetry.store.migrate_note_bindings")),
    Family("source-merge", ("verify_source_merge",), source_merge_positive, source_merge_negative,
           ("duplicate-epoch", "orphaned-child", "double-counted-total"),
           entries=("lib.telemetry.portability.merge", "lib.telemetry.portability.export",
                    "telemetry-compare.record_phase_ms")),
)


def jsonable(report: dict) -> str:
    return json.dumps({k: v for k, v in report.items()}, sort_keys=True, default=str)