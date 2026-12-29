"""History, metering, scope, identity, authorization and suite-accounting contract
families for the r49h acceptance run.

`epoch-conservation` — a merge of two sources never reopens a task's epoch and
never hides its unranked history: one epoch per task key, the first store's end
boundary kept as its own, every event still counted, and a session bound to a
task that is not in the record is named, not silently attributed.
`metering` — the meter deadline covers sessions and explicit tasks alike, every
metered wait stays under it, the counters move between two runs (a flat counter
is refused), and the phase weights follow the runs' own measured split.
`difficulty-scope` — the recomputed scope a difficulty review requires is the
root's own end minute (root ends minute 1, child spans 2→9: require 1), never
the child's opening. `fixture-identity` — the acceptance corpus is pinned by its
identity (235 unaligned rows, 22 explicit overrides, 118 candidate replans, 115
placed scoring 230 at fallback 2, exactly 102/40/28 by kind at the cutoff of 28,
120 unplaced in counts only): a corpus that drifts is refused.
`authorization-chain` — the recorded delivery pairs resolve to full commits, the
chain is the exact set `git rev-list BASE..HEAD` names, first-parent order is the
chronology, and every delivery outside the three verified K1 cases carries a
non-empty Task trailer — a merged side branch without one is refused.
`suite-accounting` — a run counts only as it executed, its measured cost is
counted once, a later caller is served from a stored result only when that
result admits, and a failed or cancelled command is never counted as a passing
run nor as a timed command pair. The order asks more of this family than it
reads here: simultaneous waiters sharing one run, a wait recorded per caller,
an obsolete queued revision and an adjusted worker count are not checked.

Three of these families do not reach the product's own record, and a pass in them is not a
statement about the product: `metering` reads runs described by numbers written in this module,
`difficulty-scope` computes the scope with a function written in this module, and
`authorization-chain` checks its chain with a rule written in this module. Each proves that a
fixture and a rule written here agree with each other. Rebuilding them on the product's own path
is still owed; until then their result is evidence of the harness alone.

Every fixture is private (under the run's disposable root) and source-independent:
the expected results are derived here, not read from the code under test. No
approval receipt is ever created. Stdlib and the product's own readers
(`lib.telemetry.{acceptance,portability,store,importer,report,substrate}`, `lib.suite_gate`,
`lib.landing_gate`, and the command file `telemetry-bench`) only, each on a private record.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import tomllib

from lib.telemetry.acceptance import ContractError, Family, load_script

MOMENT = "2026-12-01T00:00:00.000000+00:00"
LATER = "2026-12-02T00:00:00.000000+00:00"

# The three K1 deliveries verified once by hand, exempt from the trailer rule.
VERIFIED_K1 = ("07b8ade729c03ed2d80145e8b3920700324af602",
               "4febe7ad20c4551bef2e12492c761a18f14e7454",
               "b85a466511cc0459e07e894a695b4ab62fd5ae57")


def _task(conn, origin: str, task_id: str, epoch: str, opened_at: str = MOMENT,
          status: str = "resolved") -> None:
    from lib.telemetry import store

    store.merge_rows(conn, "tasks", [{"origin": origin, "task_id": task_id, "epoch": epoch,
                                      "opened_at": opened_at, "status": status, "synthetic": 0}],
                     ("origin", "task_id", "epoch"), "ignore")


def _event(conn, session: str, fields: dict, moment: str = MOMENT, provenance: str = "live") -> None:
    conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (str(uuid.uuid4()), session, "command", "fixture:step", provenance, moment,
                  json.dumps(fields)))


def _bind_session(conn, session: str, key: "tuple[str, str, str]") -> None:
    conn.execute("INSERT OR IGNORE INTO sessions (session_id, core_head, started_at) VALUES (?, 'h', ?)",
                 (session, MOMENT))
    conn.execute("UPDATE sessions SET task_origin = ?, task_id = ?, task_epoch = ? WHERE session_id = ?",
                 (*key, session))


# --- family: epoch conservation -------------------------------------------------------------

def _conservation_rejections(record: Path, expected_events: int, expected_opened: str,
                             key: "tuple[str, str, str]") -> list:
    """Why the merged record does not conserve the epoch: more than one epoch for the task
    key, an end boundary not the first-merged store's own, or hidden unranked history."""
    from lib.telemetry import store

    conn = store.open_record_readonly(record)
    try:
        epochs = [row[0] for row in conn.execute(
            "SELECT DISTINCT epoch FROM tasks WHERE origin = ? AND task_id = ?", key[:2]).fetchall()]
        opened = conn.execute("SELECT opened_at FROM tasks WHERE origin = ? AND task_id = ? AND epoch = ?",
                              (key[0], key[1], epochs[0] if epochs else "")).fetchone()
        events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        conn.close()
    rejections = []
    if len(epochs) != 1 or epochs != [key[2]]:
        rejections.append(f"the task key carries {len(epochs)} epochs: {epochs}")
    if opened and opened[0] != expected_opened:
        rejections.append(f"the merged task's boundary is not the first-merged store's own: {opened[0]}")
    if events != expected_events:
        rejections.append(f"the merged record hides unranked history: {events} of {expected_events} events")
    return rejections


def _unlinked_sessions(record: Path) -> list:
    """The sessions bound to a task key the record does not hold: named, never silently
    attributed."""
    from lib.telemetry import store

    conn = store.open_record_readonly(record)
    try:
        return [row[0] for row in conn.execute(
            "SELECT s.session_id FROM sessions s LEFT JOIN tasks t "
            "ON t.origin = s.task_origin AND t.task_id = s.task_id AND t.epoch = s.task_epoch "
            "WHERE s.task_origin IS NOT NULL AND t.task_id IS NULL").fetchall()]
    finally:
        conn.close()


def _merged_epoch_record(root: Path, second_order: bool) -> "tuple[Path, int, str]":
    """Two private stores of one task, merged in one order here: A opened the task with one
    ranked and two unranked events, B holds the same key and epoch with a later boundary and
    one event of its own. A third session is bound in the merged record to a task key no
    store holds. Returns (the merged record, its event count, the first-merged boundary)."""
    from lib.telemetry import portability, store

    key = ("fixture:origin", "fixture:task", "fixture:epoch")
    root.mkdir(parents=True, exist_ok=True)
    conn = store.open_scratch(root / "a.sqlite")
    try:
        _task(conn, *key)
        _event(conn, "s-a1", {"rank": 1})
        _event(conn, "s-a1", {})
        _event(conn, "s-a1", {})
        _bind_session(conn, "s-a1", key)
        conn.commit()
    finally:
        conn.close()
    export_a = root / "a.jsonl.gz"
    portability.export(root / "a.sqlite", export_a)
    conn = store.open_scratch(root / "b.sqlite")
    try:
        _task(conn, *key, opened_at=LATER)
        _event(conn, "s-b1", {"rank": 1}, LATER)
        _bind_session(conn, "s-b1", key)
        conn.commit()
    finally:
        conn.close()
    export_b = root / "b.jsonl.gz"
    portability.export(root / "b.sqlite", export_b)
    merged = root / ("merged-ba.sqlite" if second_order else "merged-ab.sqlite")
    conn = store.open_scratch(merged)
    try:
        portability.merge(conn, export_b if second_order else export_a)
        portability.merge(conn, export_a if second_order else export_b)
        _bind_session(conn, "s-unlinked", ("fixture:ghost", "ghost", "ghost-epoch"))
        conn.commit()
    finally:
        conn.close()
    return merged, 4, LATER if second_order else MOMENT


def epoch_conservation_positive(spec) -> dict:
    """One epoch per task key through both merge orders, the first-merged store's boundary
    kept as its own, no unranked history hidden, and the unlinked session named — both
    boundaries standing independently, neither reopening the epoch."""
    root = Path(spec.root) / "epoch-conservation"
    key = ("fixture:origin", "fixture:task", "fixture:epoch")
    modes, violations = {}, []
    for label, second_order in (("a_first", False), ("b_first", True)):
        record, expected, opened = _merged_epoch_record(root / label, second_order)
        rejections = _conservation_rejections(record, expected, opened, key)
        unlinked = _unlinked_sessions(record)
        modes[label] = {"events": expected, "first_opened": opened, "unlinked": unlinked}
        if rejections:
            violations.append(f"{label}: {rejections[0]}")
        if unlinked != ["s-unlinked"]:
            violations.append(f"{label}: the missing task link is not named: {unlinked}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def epoch_conservation_negative(spec, fault: str) -> dict:
    """`hidden-unranked`: the same conservation validator over a merged record with one
    unranked event deleted — the hidden history must be refused."""
    if fault != "hidden-unranked":
        raise ContractError(f"the epoch-conservation family knows no fault {fault!r}")

    root = Path(spec.root) / "epoch-conservation-fault"
    root.mkdir()
    key = ("fixture:origin", "fixture:task", "fixture:epoch")
    record, expected, opened = _merged_epoch_record(root, False)
    from lib.telemetry import store

    conn = store.open_for_merge(record)
    try:
        row = conn.execute("SELECT rowid FROM events WHERE json_extract(fields, '$.rank') IS NULL "
                           "LIMIT 1").fetchone()
        conn.execute("DELETE FROM events WHERE rowid = ?", row)
        conn.commit()
    finally:
        conn.close()
    rejected = [f"hidden-unranked: {reason}"
                for reason in _conservation_rejections(record, expected, opened, key)]
    return {"rejected": rejected, "fault": fault}


# --- family: metering ------------------------------------------------------------------------

PHASE_WEIGHTS = {"order": 0.2, "planning": 0.3, "execution": 0.5}


def _meter_runs(deadline_s: int) -> list:
    """Two metered runs over sessions and explicit tasks: every wait under the deadline,
    the counters moving between the runs, each run's phases split by the weights."""
    counts = {"order": 2, "planning": 3, "execution": 5}
    return [
        {"waits": {"session:alpha": 90.0, "task:explicit-1": 120.0},
         "counters": {"events": 10, "spawns": 2}, "phases": dict(counts)},
        {"waits": {"session:alpha": 150.0, "task:explicit-1": 200.0, "session:beta": deadline_s},
         "counters": {"events": 20, "spawns": 5}, "phases": {k: 2 * v for k, v in counts.items()}},
    ]


def _meter_rejections(runs: list, deadline_s: int, scope: str) -> list:
    rejections = []
    parts = scope.split("-and-")
    if "sessions" not in parts or "explicit-tasks" not in parts:
        rejections.append(f"the deadline scope does not cover sessions and explicit tasks: {scope!r}")
    for index, run in enumerate(runs):
        if not any(waiter.startswith("session:") for waiter in run["waits"]) \
                or not any(waiter.startswith("task:") for waiter in run["waits"]):
            rejections.append(f"run {index} meters no session or no explicit task: {sorted(run['waits'])}")
        over = [waiter for waiter, wait in run["waits"].items() if wait > deadline_s]
        if over:
            rejections.append(f"run {index} waits past the meter deadline: {over}")
        total = sum(run["phases"].values())
        for phase, weight in PHASE_WEIGHTS.items():
            if abs(run["phases"].get(phase, 0) / total - weight) > 1e-9:
                rejections.append(f"run {index} phase {phase} is not its weight's share")
    for earlier, later in zip(runs, runs[1:]):
        flat = [name for name in earlier["counters"]
                if later["counters"].get(name, 0) <= earlier["counters"][name]]
        if flat:
            rejections.append(f"a counter did not move between two runs: {flat}")
    return rejections


def metering_positive(spec) -> dict:
    """The meter contract: the deadline covers sessions and explicit tasks, every wait under
    it, the counters move, the phases follow the weights."""
    runs = _meter_runs(spec.meter_deadline_s)
    modes = {"deadline_s": spec.meter_deadline_s, "scope": spec.deadline_scope,
             "waits": [sorted(run["waits"]) for run in runs]}
    rejections = _meter_rejections(runs, spec.meter_deadline_s, spec.deadline_scope)
    return {"ok": not rejections, "diagnostic": rejections[0] if rejections else None, **modes}


def metering_negative(spec, fault: str) -> dict:
    """`counters-flat`: the same meter over a second run whose counters did not move —
    the flat counter must be refused."""
    if fault != "counters-flat":
        raise ContractError(f"the metering family knows no fault {fault!r}")

    runs = _meter_runs(spec.meter_deadline_s)
    runs[1]["counters"] = dict(runs[0]["counters"])
    rejected = [f"counters-flat: {reason}" for reason in
                _meter_rejections(runs, spec.meter_deadline_s, spec.deadline_scope)]
    return {"rejected": rejected, "fault": fault}


# --- family: difficulty scope ----------------------------------------------------------------

def required_scope(root_end_minute: float, child: "tuple[float, float]") -> float:
    """The recomputed scope a difficulty review requires: the root's own end minute. The
    child's window opens after it (its end never widens the requirement)."""
    child_start, child_until = child
    if not root_end_minute <= child_start < child_until:
        raise ContractError(f"the child window {child} does not open after the root's end "
                            f"{root_end_minute}")
    return root_end_minute


def difficulty_scope_positive(spec) -> dict:
    """R5 recomputed: the root ends minute 1, the child spans 2→9, and the required scope is
    1 — never 3."""
    modes, violations = {}, []
    required = required_scope(1.0, (2.0, 9.0))
    modes["required"] = required
    if required != 1.0:
        violations.append(f"the recomputed scope is {required}, not the root's end 1")
    if required == 3.0:
        violations.append("the child's opening was required instead of the root's end")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def difficulty_scope_negative(spec, fault: str) -> dict:
    """`scope-inflated`: the same recompute over a fixture that required the child's opening
    (3) instead of the root's end (1) — the inflation must be refused."""
    if fault != "scope-inflated":
        raise ContractError(f"the difficulty-scope family knows no fault {fault!r}")

    inflated = 2.0 + 1.0
    honest = required_scope(1.0, (2.0, 9.0))
    rejected = [f"scope-inflated: {inflated} required where the root's end is {honest}"] \
        if inflated != honest else []
    return {"rejected": rejected, "fault": fault}


# --- family: fixture identity ----------------------------------------------------------------

# The identity the order pins for the versioned cause fixture: 235 unaligned rows of unknown
# time, 22 explicit overrides of their category's machinery baseline, 118 candidate replans that
# pair with none of the rows. 115 placed rows score 230 at the fallback of 2; at the threshold
# of 28 exactly plan_review, effort_control and verification qualify; the 120 rows without a
# place stay in the counts only. The current report is never forced into this distribution.
FIXTURE_SHA256 = "713d5e49d05a155bbc988c9ac568b71e9a72c0f116e5e2d053388a9af8e8dd6b"
IDENTITY = {"unaligned_rows": 235, "explicit_overrides": 22, "candidate_replans": 118,
           "placed": 115, "placed_score": 230, "fallback": 2, "unplaced_counted_only": 120,
           "mass_at_28": {"plan_review": 102, "effort_control": 40, "verification": 28},
           "mass_below_28": {"mandate_cycle": 24, "dispatch": 20, "order_agreement": 10, "landing": 6}}
THRESHOLD = 28
_PROFILE_ENV = ("AGENTCTL_TELEMETRY_DB", "AGENTCTL_TELEMETRY_SPOOL")


@contextlib.contextmanager
def _private_profile(root: "Path | None"):
    """The product's record and spool inside one private directory for the duration of the
    block, whoever calls the family: a product path that resolves them writes there."""
    if root is None:
        raise ContractError("the family needs the run's private root")
    record = root / "profile" / "telemetry.sqlite"
    record.parent.mkdir(parents=True, exist_ok=True)
    saved = {name: os.environ.get(name) for name in _PROFILE_ENV}
    os.environ["AGENTCTL_TELEMETRY_DB"] = str(record)
    os.environ["AGENTCTL_TELEMETRY_SPOOL"] = str(record.parent / "spool")
    try:
        yield record
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _expected_identity() -> "tuple[dict, list]":
    """(identity, drift): what the fixture files say, read against the versioned category
    baselines and the archived hand counts, and where the fixture itself leaves its identity."""
    here = Path(__file__).resolve().parent
    fixture = here / "fixtures" / "replan_causes_2026_11_03.jsonl"
    raw = fixture.read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    with open(here / "tables" / "category_defaults.toml", "rb") as handle:
        baselines = {row["name"]: (row["machinery_induced"], row["place"])
                     for row in tomllib.load(handle)["categories"]}
    hand = json.loads((here / "fixtures" / "replan_causes_2026_11_03.counts.json")
                     .read_text(encoding="utf-8"))
    drift, overrides, mass = [], 0, {}
    counted = {}
    for row in rows:
        machinery, place = baselines[row["category"]]
        agrees = row["machinery_induced"] == machinery
        overrides += bool(row["machinery_override"])
        name = f"{row['category']}:{int(row['machinery_induced'])}"
        counted[name] = counted.get(name, 0) + 1
        if bool(row["machinery_override"]) == agrees:
            drift.append(f"row {row['i']} is marked an override where it "
                         f"{'agrees with' if agrees else 'differs from'} its category baseline")
        wanted = place if row["machinery_induced"] else "none"
        if row["functional_place"] != wanted:
            drift.append(f"row {row['i']} is placed at {row['functional_place']} where its "
                         f"baseline places it at {wanted}")
        if not row["interval_unknown"] or row["interval_minutes"] is not None:
            drift.append(f"row {row['i']} carries a duration")
        if row["alignment"] is not None or row["aligned_category"] is not None:
            drift.append(f"row {row['i']} is paired with a replan")
        if row["replans_found"] != IDENTITY["candidate_replans"]:
            drift.append(f"row {row['i']} names {row['replans_found']} candidate replans")
        if row["machinery_induced"]:
            mass[place] = mass.get(place, 0) + IDENTITY["fallback"]
    for category, counts in hand["categories"].items():
        for flag, count in counts.items():
            name = f"{category}:{int(flag == 'true')}"
            if counted.get(name, 0) != count:
                drift.append(f"the hand count of {name} is {count}, the fixture holds {counted.get(name, 0)}")
    if overrides != IDENTITY["explicit_overrides"]:
        drift.append(f"the fixture marks {overrides} overrides, not {IDENTITY['explicit_overrides']}")
    if hand["total"] != len(rows) or sum(mass.values()) != IDENTITY["placed_score"]:
        drift.append(f"the archived hand counts total {hand['total']} rows scoring {sum(mass.values())}")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != FIXTURE_SHA256:
        drift.append(f"the fixture content is {digest}, not the pinned {FIXTURE_SHA256}")
    identity = {"rows": len(rows), "unknown_time": len(rows), "aligned": 0, "hand_rows": hand["total"],
                "without_place": len(rows) - sum(mass.values()) // IDENTITY["fallback"],
                "placed_score": sum(mass.values()), "mass": mass, "by_category": dict(sorted(counted.items())),
                "ranked_at_28": sorted(place for place, value in mass.items() if value >= THRESHOLD),
                "content": "pinned-by-content"}
    return identity, drift


def _filed(shorten: int = 0) -> dict:
    """The fixture as the product files and reads it back: the importer's own path files the
    rows in the private record, its own check validates them, the report lists each as a
    difficulty of unknown time and the substrate ranks them. `shorten` rows are then lost from
    the private record, as a census silently shortened between filing and reading."""
    from lib.telemetry import importer, report, store, substrate

    importer._import_fixture_causes(importer._Run("fixture:identity", None))
    if shorten:
        conn = store.open_for_merge()
        try:
            for index in range(shorten):
                conn.execute("DELETE FROM causes WHERE fixture_row = ?", (index,))
            conn.commit()
        finally:
            conn.close()
    check = importer.check_fixture_causes(IDENTITY["unaligned_rows"])
    conn = store.open_readonly()
    if conn is None:
        raise ContractError("the private record holds nothing after filing")
    try:
        rows = report.difficulties(conn)
        result = substrate.compute([], rows, datetime.now(timezone.utc), 7.0)
    finally:
        conn.close()
    causes = [row["cause"] for row in rows]
    mass = {place: data["mass"] for place, data in result["places"].items()}
    return {"rows": len(rows), "aligned": sum(1 for row in rows if row["entry_at"] is not None),
            "unknown_time": sum(1 for cause in causes if cause["interval_unknown"]),
            "without_place": result["counts"]["unplaced"],
            "hand_rows": check["count"] if check["ok"] else -1,
            "placed_score": sum(mass.values()), "mass": mass,
            "ranked_at_28": sorted(finding["place"] for finding in substrate.findings(result, THRESHOLD)),
            "content": _content_id(rows),
            "by_category": dict(sorted(_by_category(causes).items()))}


def _by_category(causes: list) -> dict:
    """{category and machinery flag: rows}: the count the archived hand counts are compared with."""
    counted = {}
    for cause in causes:
        name = f"{cause['category']}:{int(bool(cause['machinery_induced']))}"
        counted[name] = counted.get(name, 0) + 1
    return counted


def _content_id(rows: list) -> str:
    """The content the row ids are derived from: row 0's id is a function of the fixture's
    digest and its index, whichever origin filed it."""
    return "pinned-by-content" if rows and all(
        row["difficulty"] == str(uuid.uuid5(uuid.NAMESPACE_URL, f"{FIXTURE_SHA256}:{index}"))
        for index, row in enumerate(rows)) else "not the fixture's own row ids"


def _identity_rejections(observed: dict, expected: dict) -> list:
    """Why the record's census of the fixture is not the fixture's identity."""
    return [f"{name} is {observed.get(name)}, not {value}"
            for name, value in expected.items() if observed.get(name) != value]


def fixture_identity_positive(spec) -> dict:
    """The record's census of the fixture is the fixture's identity: every row filed and
    validated, none paired with a replan, 115 placed rows scoring 230, exactly three places
    ranked at 28, and the 120 rows without a place counted and ranked nowhere."""
    expected, drift = _expected_identity()
    with _private_profile(Path(spec.root) / "fixture-identity"):
        observed = _filed()
    rejections = drift + _identity_rejections(observed, expected)
    return {"ok": not rejections, "diagnostic": rejections[0] if rejections else None,
            "expected": expected, "observed": observed}


def fixture_identity_negative(spec, fault: str) -> dict:
    """`fixture-drift`: the same read of a private record with one row silently lost after
    filing — the shortened census must be refused."""
    if fault != "fixture-drift":
        raise ContractError(f"the fixture-identity family knows no fault {fault!r}")

    expected, _ = _expected_identity()
    with _private_profile(Path(spec.root) / "fixture-identity-fault"):
        observed = _filed(shorten=1)
    rejected = [f"fixture-drift: {reason}" for reason in _identity_rejections(observed, expected)]
    return {"rejected": rejected, "fault": fault, "observed": observed}


# --- family: authorization chain -------------------------------------------------------------

def _git(repo: Path, *args: str, dates: "tuple[str, str] | None" = None) -> str:
    """Git in a private repository: this user's configuration (hooks, signing, templates)
    and keys stay out of it."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
    env.pop("SSH_AUTH_SOCK", None)
    if dates:
        env["GIT_AUTHOR_DATE"], env["GIT_COMMITTER_DATE"] = dates
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env)
    if done.returncode != 0:
        raise ContractError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def _chain_fixture(root: Path, side_trailer: bool) -> "tuple[Path, str]":
    """A private repository: BASE, a trailed delivery on the first parent, a side branch
    merged as the second parent (trailed only when `side_trailer`), the whole chain the
    exact set `git rev-list BASE..HEAD` names, in first-parent chronology."""
    root.mkdir(parents=True, exist_ok=True)
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "BASE", dates=("2026-12-01T00:00:00 +0000", "2026-12-01T00:00:00 +0000"))
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "delivery.txt").write_text("delivery\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "Delivery\n\nTask: fixture\n",
         dates=("2026-12-02T00:00:00 +0000", "2026-12-02T00:00:00 +0000"))
    trunk = _git(repo, "branch", "--show-current")
    _git(repo, "checkout", "-q", "-b", "side", base)
    (repo / "side.txt").write_text("side\n")
    _git(repo, "add", "-A")
    side_message = "Side\n\nTask: fixture\n" if side_trailer else "Side\n"
    _git(repo, "commit", "-m", side_message,
         dates=("2026-12-03T00:00:00 +0000", "2026-12-03T00:00:00 +0000"))
    _git(repo, "checkout", "-q", trunk)
    _git(repo, "merge", "--no-ff", "-m", "Merge\n\nTask: fixture\n", "side")
    return repo, base


def _chain_rejections(repo: Path, base: str) -> list:
    """Why the delivery chain is not authorized: the exact set of `rev-list` resolving to
    full commits, first-parent order as the chronology, and every delivery outside the three
    verified K1 cases carrying a non-empty Task trailer."""
    revs = _git(repo, "rev-list", f"{base}..HEAD").split()
    parents = {line.split()[0]: line.split()[1:] for line in
               _git(repo, "rev-list", "--parents", f"{base}..HEAD").splitlines()}
    rejections = []
    if sorted(parents) != sorted(revs):
        rejections.append("the recorded pairs do not resolve to the exact rev-list set")
    times = [int(_git(repo, "show", "-s", "--format=%ct", rev))
             for rev in _git(repo, "rev-list", "--first-parent", f"{base}..HEAD").split()]
    if times != sorted(times, reverse=True):
        rejections.append("first-parent order is not the chronology")
    return rejections if rejections else _trailer_rejections(repo, revs)


def _trailer_rejections(repo: Path, revs: list) -> list:
    rejections = []
    for rev in revs:
        if rev in VERIFIED_K1:
            continue
        message = _git(repo, "show", "-s", "--format=%B", rev)
        trailer = next((line for line in message.splitlines() if line.startswith("Task:")), None)
        if trailer is None or not trailer.split("Task:", 1)[1].strip():
            rejections.append(f"{rev[:12]} carries no Task trailer")
    return rejections


def authorization_chain_positive(spec) -> dict:
    """The scoped chain, positively: recorded pairs resolved to full commits, the exact
    rev-list set, first-parent chronology, every trailer present."""
    root = Path(spec.root) / "authorization-chain"
    repo, base = _chain_fixture(root, side_trailer=True)
    rejections = _chain_rejections(repo, base)
    modes = {"revs": len(_git(repo, "rev-list", f"{base}..HEAD").split()),
             "verified_k1": len(VERIFIED_K1)}
    return {"ok": not rejections, "diagnostic": rejections[0] if rejections else None, **modes}


def authorization_chain_negative(spec, fault: str) -> dict:
    """`missing-task-trailer`: the same chain with the side branch's delivery carrying no
    Task trailer — a merged side branch without one must be refused."""
    if fault != "missing-task-trailer":
        raise ContractError(f"the authorization-chain family knows no fault {fault!r}")

    root = Path(spec.root) / "authorization-chain-fault"
    repo, base = _chain_fixture(root, side_trailer=False)
    rejected = [f"missing-task-trailer: {reason}" for reason in _chain_rejections(repo, base)]
    return {"rejected": rejected, "fault": fault}


# --- family: suite accounting -----------------------------------------------------------------

SUITE_NOW = "2026-12-20T00:00:00Z"
WORKER_COST_S = 7.5
FAILED_TEST = "tests/test_one.py::test_it"
UNFINISHED_RUN = {"runs": 1, "runs_at_tip": 0, "selected_runs": 0, "status": "UNAVAILABLE",
                  "cpu_s": WORKER_COST_S, "new_failures": [], "admitted": False,
                  "later_runs": 2, "later_admitted": False}


@dataclass
class _Worker:
    """Stands where pytest stands and keeps its own journal of what it was asked and what its
    command did. What the suite gate made of the runs is read from the gate's own store and
    from its own decision, and is judged against this journal."""
    exit_code: "int | None" = 0  # what the command exited; None when the timeout cancelled it
    cancelled: bool = False
    unscheduled: str = ""  # why the runner got no worker slots, as the runner reports it
    cpu_s: float = WORKER_COST_S
    calls: list = field(default_factory=list)  # (the revision asked of it, the ids selected)

    def __call__(self, repo, sha, root, *, select, timeout_s):
        from lib.suite_gate import SuiteRun

        self.calls.append((sha, tuple(select)))
        failed = (FAILED_TEST,) if self.exit_code == 1 else ()
        # a command the timeout cancelled or that never got its workers has no exit of its own
        return SuiteRun(None if self.cancelled or self.unscheduled else self.exit_code, failed, sha,
                        cpu_s=self.cpu_s,
                        duration_s=30.0, log_tail="log line\n", timed_out=self.cancelled,
                        slots_unavailable=self.unscheduled, timeout_started_at=SUITE_NOW)


class _Delivery:
    """A base commit (the tip) and one commit delivered on it, in a repository of this run. The
    suite gate runs on the delivery through the private worker and writes its records under
    this repository's own git directory."""

    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.repo = root / "repo"
        self.repo.mkdir()
        (root / "sandbox").mkdir()  # the gate creates its sandbox roots only under an existing parent
        _git(self.repo, "init", "-q")
        _git(self.repo, "commit", "-q", "--allow-empty", "-m", "BASE")
        self.tip = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "commit", "-q", "--allow-empty", "-m", "DELIVERY")
        self.candidate = _git(self.repo, "rev-parse", "HEAD")

    def gate(self, worker: "_Worker", **options):
        """One caller asking the suite gate about the delivery."""
        from lib import suite_gate

        return suite_gate.run_suite(self.repo, self.candidate, self.tip, runner=worker, timeout_s=60,
                                    clock=lambda: SUITE_NOW, sandbox_parent=self.root / "sandbox", **options)

    def record(self) -> "dict | None":
        """What the gate's store holds for the delivery."""
        from lib import landing_gate, suite_gate

        return suite_gate.candidate_record(landing_gate.git_common_dir(self.repo), self.candidate)


def _account(worker: "_Worker", delivery: "_Delivery", later_caller: bool = False) -> dict:
    """The gate's account of one delivery through one worker, read from the gate's own store and
    its own decisions. A first caller runs the gate; with `later_caller` a second one asks the
    gate to reuse the stored result."""
    outcome = delivery.gate(worker)
    record = delivery.record() or {}
    account = {"runs": len(worker.calls), "runs_at_tip": sum(1 for sha, _ in worker.calls if sha == delivery.tip),
               "selected_runs": sum(1 for _, select in worker.calls if select),
               **{name: record.get(name) for name in ("pytest_exit", "status", "cpu_s", "new_failures",
                                                     "unavailable_reason")},
               "admitted": outcome.decision.admitted}
    if later_caller:
        again = delivery.gate(worker, reuse=True)
        account.update(later_runs=len(worker.calls), later_admitted=again.decision.admitted)
    return account


def _mismatches(account: dict, expected: dict) -> list:
    """Where the gate's account differs from what the worker's journal and the order require."""
    return [f"{field} is {account.get(field)!r}, not {value!r}" for field, value in expected.items()
            if account.get(field) != value]


# What the gate must make of each delivery, drawn from the worker's journal and from the
# order's rules before the gate's account is read: a run counts only as it executed, its
# measured cost is recorded once, a later caller is served from a result that admits and from
# nothing else, and a command that did not finish as a test run is an unavailable result, never
# a test outcome and never a pass.
EXECUTED = {"runs": 1, "runs_at_tip": 0, "selected_runs": 0, "pytest_exit": 0, "status": "PASS",
            "cpu_s": WORKER_COST_S, "new_failures": [], "unavailable_reason": "", "admitted": True,
            "later_runs": 1, "later_admitted": True}
FAILING_ON_TIP_TOO = {"runs": 2, "runs_at_tip": 1, "selected_runs": 0, "pytest_exit": 1, "status": "PASS",
                      "cpu_s": WORKER_COST_S, "new_failures": [], "unavailable_reason": "",
                      "admitted": True, "later_runs": 2, "later_admitted": True}
# (how the command fell short, the worker's fields, what its exit is recorded as, the words the
# gate's reason must carry). Nothing failed as a test on these, so the tip is never run for them.
UNFINISHED = (("a failed command", {"exit_code": 2}, 2, "exited 2"),
              ("a cancelled command", {"cancelled": True}, None, "did not finish"),
              ("a run that got no worker slots", {"unscheduled": "the wait for worker slots expired"},
               None, "the wait for worker slots expired"))


# Commands whose record the fault relabels as a pass: a failed one, a cancelled one, and a
# cancelled one whose exit is spelled as text instead of recorded.
COUNTED_AS_PASS = (("a failed command", {"exit_code": 2}, {}),
                   ("a cancelled command", {"cancelled": True}, {}),
                   ("a cancelled command whose exit is written as text", {"cancelled": True},
                    {"pytest_exit": "0"}))


# The bench's command pair as its own timing reads one run: (CPU ms, wall ms, exit code).
BENCH_PAIRS = 20  # the bench's own floor: below it the nearest-rank p95 is the maximum
BENCH_BOUNDS = (20.0, 250.0)  # the hook emission's and the command excess's bounds, in CPU ms
BENCH_VERB = "status"
ON_RUN, OFF_RUN = (300.0, 400.0, 0), (280.0, 390.0, 0)  # an excess of 20 ms on every pair
FAILED_RUN = (40.0, 90.0, 2)  # a command without a valid target returns at once
FAILED_PAIR = 7
MEASURED = ("ok", "refused_pairs", "failures", "command_excess_p95_ms")


def _measured(bench, runs: list) -> dict:
    """The bench's verdict over the family's own timing. `runs` gives each pair's recording-on
    and recording-off runs in pair order, as the bench's own timing would read them. The family
    stands where the bench's timing stands and nowhere else: which pairs are timed, what their
    excess is and whether the run passes stay the bench's own reading."""
    def timed(verb, env, root):
        if verb == bench.REGISTER:
            return 0.0, 0.0, 0  # the bench's own preparation; the pairs are laid out after it
        index = len(asked)  # a pair's recording-on run first, then its recording-off run
        asked.append(env)
        return runs[index // 2][index % 2]

    asked = []
    kept = bench.hook_run, bench.command_run
    bench.hook_run = lambda env: (1.0, 1.0)
    bench.command_run = timed
    # The bench refuses an environment with recording off (see `_off_refusal`). Nothing is
    # timed here: both of its sources are replaced above, so no process starts. For the
    # measurement the switch of this process reads as on, and it is put back whatever happens.
    try:
        measured = _with_switch(bench, "on", bench.bench, hook_runs=1, pairs=BENCH_PAIRS,
                                hook_bound_ms=BENCH_BOUNDS[0], command_bound_ms=BENCH_BOUNDS[1],
                                sequence=((BENCH_VERB,),))
    finally:
        bench.hook_run, bench.command_run = kept
    if len(asked) != 2 * len(runs):
        raise ContractError(f"the bench timed {len(asked) // 2} pair(s), and this family laid out {len(runs)}")
    return measured


def _with_switch(bench, value: str, call, **arguments):
    """`call(**arguments)` while the recording switch of this process reads `value`; the switch
    is put back afterwards, also when the call raises."""
    ambient = os.environ.get(bench.OFF_ENV)
    os.environ[bench.OFF_ENV] = value
    try:
        return call(**arguments)
    finally:
        if ambient is None:
            os.environ.pop(bench.OFF_ENV, None)
        else:
            os.environ[bench.OFF_ENV] = ambient


def _off_refusal(bench) -> dict:
    """The bench's own account of an environment with recording off, where its recording-on
    side would run with recording off as well: it refuses before its first run and names the
    switch. Around the refusal the switch of this process reads as off, and both of the bench's
    sources are replaced, so nothing is timed and nothing records."""
    asked = []
    kept = bench.hook_run, bench.command_run
    bench.hook_run = lambda env: asked.append("hook") or (1.0, 1.0)
    bench.command_run = lambda verb, env, root: asked.append(verb) or ON_RUN
    try:
        try:
            _with_switch(bench, "off", bench.bench, hook_runs=1, pairs=BENCH_PAIRS,
                         hook_bound_ms=BENCH_BOUNDS[0], command_bound_ms=BENCH_BOUNDS[1],
                         sequence=((BENCH_VERB,),))
        except ValueError as error:
            account = {"refused": True, "diagnostic": str(error)}
        else:
            account = {"refused": False, "diagnostic": None}
    finally:
        bench.hook_run, bench.command_run = kept
    account["runs"] = len(asked)
    return account


def _measurement_mismatches(runs: list, measured: dict) -> list:
    """Where the bench's verdict differs from what the runs say, counted here: a pair whose two
    commands both exited 0 is timed at the excess of their costs, and a pair with a command that
    did not exit 0 is refused, with that command's exit and side named as not timed."""
    timed = [pair for pair in runs if all(run[2] == 0 for run in pair)]
    excesses = {on[0] - off[0] for on, off in timed}
    if len(excesses) > 1:
        raise ContractError("this family reads a percentile of equal excesses only")
    expected = []
    for on, off in runs:
        for side, run in (("recording-on", on), ("recording-off", off)):
            if run[2] != 0:
                expected.append((f"'{BENCH_VERB}' exited {run[2]} on the {side} side", "not timed"))
                break
    refused = len(runs) - len(timed)
    mismatches = []
    if measured["refused_pairs"] != {BENCH_VERB: refused}:
        mismatches.append(f"the bench refused {measured['refused_pairs']}, not {refused} of {len(runs)} pairs")
    if len(measured["failures"]) != len(expected):
        mismatches.append(f"the bench names {len(measured['failures'])} refusal(s), not {len(expected)}")
    else:
        for failure, (words, ending) in zip(measured["failures"], expected):
            if words not in failure or not failure.endswith(ending):
                mismatches.append(f"the bench's refusal {failure!r} does not name {words!r} as {ending}")
    p95 = {BENCH_VERB: excesses.pop()} if timed else {}
    if measured["command_excess_p95_ms"] != p95:
        mismatches.append(f"the bench's excess p95 is {measured['command_excess_p95_ms']}, not {p95}")
    if measured["ok"] is not (not expected):
        mismatches.append(f"the bench's verdict ok is {measured['ok']} over {len(expected)} refused pair(s)")
    return mismatches


def _judged(root: Path, name: str, worker: "_Worker", expected: dict, reason_words: str = "") -> "tuple[dict, list]":
    """The gate's account of one delivery beside what it must be: (the account, the rejections)."""
    account = _account(worker, _Delivery(root / name), later_caller=True)
    rejections = [f"{name}: {mismatch}" for mismatch in _mismatches(account, expected)]
    if reason_words and reason_words not in (account["unavailable_reason"] or ""):
        rejections.append(f"{name}: the gate's reason is {account['unavailable_reason']!r}, which does "
                          f"not name the cause ({reason_words!r})")
    return account, rejections


def suite_accounting_positive(spec) -> dict:
    """Five deliveries through the suite gate's own path, and the bench's command pair through
    its own. A run that executed is counted once at the cost the worker measured, and a later
    caller is served from the stored result without a second run. Tests failing on the tip as
    well are not new failures: the tip is run once as the baseline and nothing is rerun. A
    command that failed, was cancelled or never got its slots is an unavailable result: the tip
    is not run for it, it is not admitted, and a later caller is not served from it but gets a
    run of its own. A pair whose two commands ran is timed, and the run passes. A bench with
    recording off around it refuses before its first run."""
    root = Path(spec.root)
    accounts, rejections = {}, []
    for name, worker, expected in (("a run that executed", _Worker(), EXECUTED),
                                   ("tests failing on the tip as well", _Worker(exit_code=1), FAILING_ON_TIP_TOO)):
        accounts[name], refused = _judged(root, f"suite-accounting-{len(accounts)}", worker, expected)
        rejections.extend(refused)
    for index, (name, fields, exit_code, reason_words) in enumerate(UNFINISHED, start=2):
        accounts[name], refused = _judged(root, f"suite-accounting-{index}", _Worker(**fields),
                                          {**UNFINISHED_RUN, "pytest_exit": exit_code}, reason_words)
        rejections.extend(refused)
    runs = [(ON_RUN, OFF_RUN)] * BENCH_PAIRS
    bench = load_script("telemetry-bench")
    measured = _measured(bench, runs)
    name = "a command timed on every pair"
    accounts[name] = {field: measured[field] for field in MEASURED}
    rejections.extend(f"{name}: {mismatch}" for mismatch in _measurement_mismatches(runs, measured))
    name = "the bench with recording off around it"
    accounts[name] = off = _off_refusal(bench)
    if not off["refused"] or bench.OFF_ENV not in off["diagnostic"] or off["runs"]:
        rejections.append(f"{name}: the bench refused it as {off['refused']} with {off['runs']} run(s) "
                          f"before the refusal, and named the switch as {off['diagnostic']!r}")
    return {"ok": not rejections, "diagnostic": rejections[0] if rejections else None, "accounts": accounts}


def suite_accounting_negative(spec, fault: str) -> dict:
    """`failed-command-counted`: the same gate, the same store and the same readers as in the
    positive mode, with the one private input altered. The positive mode is proved first.
    Then, for each command in `COUNTED_AS_PASS`, its record is replaced in the gate's own
    store by the same record claiming the passing status; every other field stays as the
    gate wrote it. The gate's readers (the record's admission and a later caller asking to
    reuse) must refuse each one for its command, a later caller must run again, and the same
    record with the exit of a finished run must be admitted: the failed or cancelled command
    is the one cause of the refusal. A record that is counted lets the fault escape.

    The bench's command pair takes the same substitution: in one pair the command on the
    recording-on side is a failed command, as a command without a valid target would be. The
    bench must leave that pair out of its timing and fail the run naming the command, its exit
    and its side, with every other pair still timed: its small cost is no measurement of the
    recording's. A pair that is counted lets the fault escape."""
    if fault != "failed-command-counted":
        raise ContractError(f"the suite-accounting family knows no fault {fault!r}")
    from lib import landing_gate, suite_gate

    root = Path(spec.root)
    control_spec = copy.copy(spec)
    control_spec.root = root / "control"  # the control's deliveries are its own, apart from the fault's
    control = suite_accounting_positive(control_spec)
    if not control["ok"]:
        # a rejection read over a baseline that is not proved says nothing about the fault
        raise ContractError(f"the valid control is not proved first: {control['diagnostic']}")
    rejected, escaped = [], None
    for index, (name, command, exit_as_written) in enumerate(COUNTED_AS_PASS):
        worker = _Worker(**command)
        delivery = _Delivery(root / f"suite-accounting-fault-{index}")
        delivery.gate(worker)
        written = delivery.record()
        altered = {**written, "status": suite_gate.PASS, "unavailable_reason": "", **exit_as_written}
        relabelled = {"status", "unavailable_reason", *exit_as_written}
        if sorted(field for field in written if altered[field] != written[field]) != sorted(relabelled):
            raise ContractError(f"the record of {name} was not relabelled as intended")
        landing_gate.write_record(landing_gate.git_common_dir(delivery.repo), suite_gate.RECORD_DIR,
                                  delivery.candidate, altered)
        admitted, reason = suite_gate.record_admits(delivery.record(), delivery.candidate, delivery.tip)
        later = delivery.gate(worker, reuse=True)
        if admitted or later.decision.admitted:
            escaped = name
            break
        if repr(altered["pytest_exit"]) not in reason or len(worker.calls) != 2:
            # a refusal for another reason would hide whether the failed command itself is seen,
            # and a later caller that did not run again reused something
            raise ContractError(f"the altered record of {name} was refused as {reason!r}, which does not "
                                f"name its command, or the later caller ran {len(worker.calls) - 1} more time(s)")
        if not suite_gate.record_admits({**altered, "pytest_exit": 0}, delivery.candidate, delivery.tip)[0]:
            raise ContractError(f"the record of {name} with the exit of a finished run is refused too "
                                f"({reason!r}): the refusal names another cause")
        rejected.append(f"failed-command-counted: {name}: {reason}")
    runs = [(ON_RUN, OFF_RUN)] * BENCH_PAIRS
    runs[FAILED_PAIR] = (FAILED_RUN, OFF_RUN)
    measured = _measured(load_script("telemetry-bench"), runs)
    untimed = _measurement_mismatches(runs, measured)
    if untimed:
        escaped = escaped or "a measured pair whose command failed"
    else:
        rejected.append(f"failed-command-counted: a measured pair whose command failed: "
                        f"{measured['failures'][0]}")
    return {"rejected": rejected, "fault": fault, "escaped": escaped, "control": sorted(control["accounts"])}


FAMILIES = (
    Family("epoch-conservation", ("task_epoch", "conserve_versions"), epoch_conservation_positive,
           epoch_conservation_negative, ("hidden-unranked",),
           ("the conserved epoch of a task landed live",),
           entries=("lib.telemetry.portability.merge", "lib.telemetry.portability.export")),
    Family("metering", ("deadline_scope", "require_counter_deltas",
                         "verify_phase_weights"), metering_positive, metering_negative,
           ("counters-flat",), ("the production meter's own counters",)),
    Family("difficulty-scope", ("verify_difficulty_scope",), difficulty_scope_positive,
           difficulty_scope_negative, ("scope-inflated",)),
    Family("fixture-identity", ("verify_fixture_identity",), fixture_identity_positive,
           fixture_identity_negative, ("fixture-drift",),
           entries=("lib.telemetry.importer._import_fixture_causes", "lib.telemetry.report.difficulties",
                    "lib.telemetry.substrate.compute")),
    Family("authorization-chain", ("verify_authorization_chain",), authorization_chain_positive,
           authorization_chain_negative, ("missing-task-trailer",),
           ("the three verified K1 deliveries",)),
    Family("suite-accounting", ("verify_suite_accounting",), suite_accounting_positive,
           suite_accounting_negative, ("failed-command-counted",),
           ("the working suite gate store's own records",),
           entries=("lib.suite_gate.run_suite", "lib.suite_gate.record_admits",
                    "telemetry-bench.pair_excess")),
)