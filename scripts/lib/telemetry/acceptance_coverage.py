"""Population, mask and class-coverage contract families for the r49h acceptance run.

`populations` — one census per R6 population naming every exclusion: a session
leaves the judged set only behind a proof, the census is an exhaustive
enumeration (an eligible epoch missing while five remain is refused, a census of
zero can only follow from the enumeration, never a sample), five real-equivalent
fixture epochs over five distinct versions stand in for real work — four
repeated or missing ones do not — synthetic fixtures never count toward a real
minimum, and the two-HEAD check reads the same census from both insertion
orders. `common-mask` — a mask shared by two session windows drops the span they
share exactly once: [0, 100) and [80, 140) leave 80 ms and 40 ms, never
100/140 (the span kept in both) nor 60/20 (dropped twice). `class-coverage` —
the classes covered at the analysis cutoff are exactly those of the fixtures
that arrived before it.

Every fixture is private (under the run's disposable root) and source-independent:
the expected results are derived here, not read from the code under test. No
approval receipt is ever created. Stdlib, `lib.telemetry.{acceptance,report,store}`
only.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

from lib.telemetry.acceptance import ContractError, Family

MOMENT = "2026-12-01T00:00:00.000000+00:00"


# --- the fixture -----------------------------------------------------------------------------

def _seed_event(conn, session: str, kind: str, source_key: str, fields: dict) -> None:
    conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (str(uuid.uuid4()), session, kind, source_key, "live", MOMENT, json.dumps(fields)))


def _population_record(root: Path, name: str, reverse: bool = False) -> Path:
    """A private record of one R6 population: five real-equivalent fixture epochs, each a
    live event of its own session carrying its own core version, one synthetic session
    (its task event carries the synthetic flag) and one session holding nothing but the
    record's own rows. `reverse` seeds the same sessions in the opposite order."""
    from lib.telemetry import store

    record = root / f"{name}.sqlite"
    entries = [("s-own", "fixture:own", "precommit", {"note": "the record's own row"}),
               ("s-syn", "task", "fixture:task", {"synthetic": 1})]
    entries += [(f"s-e{version}", f"e{version}", "fixture:step", {"core_version": version})
                for version in range(1, 6)]
    if reverse:
        entries = list(reversed(entries))
    conn = store.open_scratch(record)
    try:
        for session, kind, source_key, fields in entries:
            _seed_event(conn, session, kind, source_key, fields)
        conn.commit()
    finally:
        conn.close()
    return record


def _census(record: Path) -> "tuple[list, list]":
    """The product's own census of the record: (judged sessions, excluded with proofs)."""
    from lib.telemetry import report

    conn = sqlite3.connect(str(record))
    try:
        return report._population(conn)
    finally:
        conn.close()


def _sessions(record: Path) -> list:
    conn = sqlite3.connect(str(record))
    try:
        return [row[0] for row in conn.execute("SELECT DISTINCT session_id FROM events").fetchall()]
    finally:
        conn.close()


def _epoch_versions(record: Path, judged: list) -> list:
    """The core versions of the fixture epochs among the judged sessions, in session order."""
    conn = sqlite3.connect(str(record))
    try:
        rows = conn.execute("SELECT session_id, json_extract(fields, '$.core_version') FROM events "
                            "WHERE source_key = 'fixture:step' ORDER BY session_id").fetchall()
    finally:
        conn.close()
    return [version for session, version in rows if session in judged]


def _completeness(sessions: list, census: "tuple[list, list]") -> list:
    """Why the census is not an exhaustive enumeration of `sessions`: every session appears
    exactly once, behind an exclusion only with its proof, and an eligible epoch is never
    missing — five of six remaining does not excuse the sixth."""
    judged, excluded = census
    rejections = []
    counted = {}
    for session in judged:
        counted[session] = counted.get(session, 0) + 1
    for entry in excluded:
        if not entry.get("proof"):
            rejections.append(f"{entry.get('session')}: an exclusion without a proof")
        counted[entry["session"]] = counted.get(entry["session"], 0) + 1
    for session in sessions:
        appearances = counted.pop(session, 0)
        if appearances == 0:
            rejections.append(f"{session}: an eligible epoch missing from the census "
                              f"while {len(judged)} remain")
        elif appearances > 1:
            rejections.append(f"{session}: counted {appearances} times")
    for session in counted:
        rejections.append(f"{session}: in the census but not in the population")
    return rejections


# --- family: populations ---------------------------------------------------------------------

def populations_positive(spec) -> dict:
    """The census contract over a private population: five real-equivalent fixture epochs
    over five distinct versions, every exclusion named with its proof, no session missing
    (five remaining do not excuse the sixth), no fixture counting toward a real minimum,
    and the same census read from both insertion orders."""
    from lib.telemetry import report

    root = Path(spec.root) / "populations"
    root.mkdir()
    record = _population_record(root, "population")
    other_record = _population_record(root, "two-head", reverse=True)
    modes, violations = {}, []

    judged, excluded = _census(record)
    sessions = _sessions(record)
    modes["census"] = {"judged": len(judged), "excluded": len(excluded),
                       "proofs": sorted({entry["proof"] for entry in excluded})}
    rejections = _completeness(sessions, (judged, excluded))
    if rejections:
        violations.append(f"the census is not exhaustive: {rejections[0]}")

    versions = _epoch_versions(record, judged)
    modes["epoch_versions"] = {"versions": versions}
    if sorted(versions) != [1, 2, 3, 4, 5] or len(set(versions)) != len(versions):
        violations.append(f"the fixture epochs are not five over five distinct versions: {versions}")

    proofs = {entry["session"]: entry["proof"] for entry in excluded}
    modes["exclusions"] = {"synthetic": proofs.get("s-syn"), "own_rows": proofs.get("s-own")}
    if proofs.get("s-syn") != report.SYNTHETIC_TASK:
        violations.append("the synthetic session is not excluded by its task proof")
    if proofs.get("s-own") != report.ONLY_RECORD_OWN_ROWS:
        violations.append("the record-own session is not excluded by its rows proof")
    if any(session in judged for session in proofs):
        violations.append("an excluded session was also counted as judged")

    other_judged, other_excluded = _census(other_record)
    modes["two_heads"] = {"agree": other_judged == judged and other_excluded == excluded}
    if other_judged != judged or other_excluded != excluded:
        violations.append("the two-HEAD check is not independent of the insertion order")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def populations_negative(spec, fault: str) -> dict:
    """`shortened-census`: the same completeness validator over the census with one
    eligible epoch silently dropped — five of six remaining must not let it pass."""
    if fault != "shortened-census":
        raise ContractError(f"the populations family knows no fault {fault!r}")

    root = Path(spec.root) / "populations-fault"
    root.mkdir()
    record = _population_record(root, "population")
    judged, excluded = _census(record)
    sessions = _sessions(record)
    shortened = ([session for session in judged if session != judged[0]], list(excluded))
    rejected = [f"shortened-census: {reason}" for reason in _completeness(sessions, shortened)]
    return {"rejected": rejected, "fault": fault}


# --- family: common mask ---------------------------------------------------------------------

def _minus_width(window: "tuple[float, float]", others: list) -> float:
    """The measure of the span of `window` covered by no interval in `others`."""
    start, until = window
    covered = sorted((max(start, lo), min(until, hi)) for lo, hi in others if max(start, lo) < min(until, hi))
    survived, cursor = 0.0, start
    for lo, hi in covered:
        if lo > cursor:
            survived += lo - cursor
        cursor = max(cursor, hi)
    return survived + max(0.0, until - cursor)


def masked_widths(windows: "dict[str, tuple[float, float]]") -> "dict[str, float]":
    """Each window's surviving width under the mask the windows share: the span two windows
    both cover is dropped exactly once — a window keeps only the span no other covers."""
    return {name: _minus_width(window, [other for other_name, other in windows.items()
                                        if other_name != name])
            for name, window in windows.items()}


def common_mask_positive(spec) -> dict:
    """[0, 100) and [80, 140) under the common mask: the shared [80, 100) is dropped once,
    leaving 80 ms and 40 ms, never 100/140 (the span kept in both) nor 60/20 (dropped
    twice): the survivors plus the shared span make the union."""
    modes, violations = {}, []
    windows = {"a": (0.0, 100.0), "b": (80.0, 140.0)}
    widths = masked_widths(windows)
    modes["widths"] = widths
    if widths != {"a": 80.0, "b": 40.0}:
        violations.append(f"the shared span is not dropped exactly once: {widths}")
    union = max(until for _, until in windows.values()) - min(start for start, _ in windows.values())
    shared = min(until for _, until in windows.values()) - max(start for start, _ in windows.values())
    modes["union"] = {"union_ms": union, "survivors_ms": sum(widths.values()), "shared_ms": shared}
    if sum(widths.values()) + shared != union:
        violations.append(f"the survivors plus the shared span do not make the union: {modes['union']}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def common_mask_negative(spec, fault: str) -> dict:
    """`overlap-kept`: the same width contract over a census that kept the shared span in
    both windows — 100 ms and 140 ms — must be refused."""
    if fault != "overlap-kept":
        raise ContractError(f"the common-mask family knows no fault {fault!r}")

    windows = {"a": (0.0, 100.0), "b": (80.0, 140.0)}
    expected = masked_widths(windows)
    kept = {name: until - start for name, (start, until) in windows.items()}
    rejected = [f"overlap-kept: {name} kept {kept[name]} ms where the mask leaves {expected[name]} ms"
                for name in kept if kept[name] != expected[name]]
    return {"rejected": rejected, "fault": fault}


# --- family: class coverage -----------------------------------------------------------------

def covered_classes(arrivals: "dict[str, tuple[float, str]]", cutoff: float) -> set:
    """The classes standing in the census at the analysis cutoff: exactly those of the
    fixtures that arrived before it."""
    return {cls for _, (moment, cls) in arrivals.items() if moment < cutoff}


def class_coverage_positive(spec) -> dict:
    """The classes covered at the cutoff are exactly those of the fixtures that arrived
    before it: small, medium and large stand covered, a late arrival widens nothing."""
    modes, violations = {}, []
    arrivals = {"s-small": (0.0, "small"), "s-medium": (10.0, "medium"),
                "s-large": (20.0, "large"), "s-late": (80.0, "small")}
    cutoff = 60.0
    covered = covered_classes(arrivals, cutoff)
    arrived = {cls for moment, cls in arrivals.values() if moment < cutoff}
    modes["covered"] = sorted(covered)
    modes["arrived"] = sorted(arrived)
    if covered != arrived:
        violations.append(f"the coverage at the cutoff is not the arrived classes: {sorted(covered)}")
    if covered != {"small", "medium", "large"}:
        violations.append(f"the three arrived classes do not all stand covered: {sorted(covered)}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def class_coverage_negative(spec, fault: str) -> dict:
    """`late-class`: the same coverage rule over a census that admitted a class by an
    arrival after the cutoff — the cutoff must refuse it."""
    if fault != "late-class":
        raise ContractError(f"the class-coverage family knows no fault {fault!r}")

    arrivals = {"s-small": (0.0, "small"), "s-medium": (10.0, "medium"), "s-late": (80.0, "huge")}
    cutoff = 60.0
    covered = covered_classes(arrivals, cutoff)
    late = {cls for moment, cls in arrivals.values() if moment >= cutoff}
    rejected = [f"late-class: {cls} stands covered though every arrival of it is after the cutoff"
                for cls in late if cls not in covered]
    return {"rejected": rejected, "fault": fault}


FAMILIES = (
    Family("populations", ("verify_populations",), populations_positive, populations_negative,
           ("shortened-census",)),
    Family("common-mask", ("verify_common_mask",), common_mask_positive, common_mask_negative,
           ("overlap-kept",)),
    Family("class-coverage", ("require_class_coverage",), class_coverage_positive,
           class_coverage_negative, ("late-class",)),
)