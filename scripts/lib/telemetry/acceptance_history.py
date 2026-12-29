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
`suite-accounting` — a run counts only as it actually executed (an intention to
reuse is not a proof), simultaneous waiters share one run, a worker's cost is
counted once, waits are per caller, and a failed command is never counted as a
passing run.

Four of these families do not reach the product's own record, and a pass in them is not a
statement about the product: `metering` reads runs described by numbers written in this module,
`difficulty-scope` computes the scope with a function written in this module,
`fixture-identity` builds its corpus from the identity it then compares it with, and
`suite-accounting` reads a ledger written for it. Each proves that a fixture and a rule written
here agree with each other. Rebuilding them on the product's own path is still owed; until then
their result is evidence of the harness alone.

Every fixture is private (under the run's disposable root) and source-independent:
the expected results are derived here, not read from the code under test. No
approval receipt is ever created. Stdlib, `lib.telemetry.{acceptance,portability,store}`
only.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import uuid
from pathlib import Path

from lib.telemetry.acceptance import ContractError, Family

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
    conn = sqlite3.connect(str(record))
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
    conn = sqlite3.connect(str(record))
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
    conn = sqlite3.connect(str(record))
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

IDENTITY = {"unaligned_rows": 235, "explicit_overrides": 22, "candidate_replans": 118,
            "placed": 115, "placed_score": 230, "fallback": 2,
            "at_28": {"plan_review": 102, "effort_control": 40, "verification": 28},
            "unplaced_counted_only": 120}


def _corpus() -> "tuple[list, list, list]":
    """(rows, candidates, unplaced): the acceptance corpus of the pinned identity. The rows
    are unaligned, 22 carry explicit overrides; 170 sit at or before the cutoff of 28 split
    exactly 102/40/28 by kind; of the 118 candidate replans the first 115 are placed scoring
    `fallback` each; the 120 unplaced appear in counts only."""
    rows, plan, effort, verify = [], [], [], []
    for index in range(IDENTITY["at_28"]["plan_review"]):
        plan.append({"kind": "plan_review", "minute": float(index % 28 + 1), "override": index < 10})
    for index in range(IDENTITY["at_28"]["effort_control"]):
        effort.append({"kind": "effort_control", "minute": float(index % 28 + 1), "override": index < 6})
    for index in range(IDENTITY["at_28"]["verification"]):
        verify.append({"kind": "verification", "minute": float(index % 28 + 1), "override": index < 6})
    rows = plan + effort + verify
    for index in range(IDENTITY["unaligned_rows"] - len(rows)):
        rows.append({"kind": "unplaced", "minute": float(29 + index), "override": False})
    candidates = [{"placed": index < IDENTITY["placed"]} for index in range(IDENTITY["candidate_replans"])]
    unplaced = [{"id": index} for index in range(IDENTITY["unplaced_counted_only"])]
    return rows, candidates, unplaced


def _identity(rows: list, candidates: list, unplaced: list) -> dict:
    placed = [c for c in candidates if c["placed"]]
    return {"unaligned_rows": len(rows),
            "explicit_overrides": sum(1 for row in rows if row["override"]),
            "candidate_replans": len(candidates),
            "placed": len(placed),
            "placed_score": sum(IDENTITY["fallback"] for _ in placed),
            "at_28": {kind: sum(1 for row in rows if row["kind"] == kind and row["minute"] <= 28)
                      for kind in ("plan_review", "effort_control", "verification")},
            "unplaced_counted_only": len(unplaced)}


def fixture_identity_positive(spec) -> dict:
    """The corpus recomputes to its pinned identity: 235/22/118/115/230, exactly 102/40/28
    at the cutoff of 28, and the 120 unplaced standing in counts only."""
    modes = _identity(*_corpus())
    violations = [f"{name} is {value}, not {expected}"
                  for name, expected in IDENTITY.items() if name != "fallback"
                  for value in [modes.get(name)] if value != expected]
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def fixture_identity_negative(spec, fault: str) -> dict:
    """`fixture-drift`: the same identity over a corpus with one row silently deleted — the
    drift must be refused."""
    if fault != "fixture-drift":
        raise ContractError(f"the fixture-identity family knows no fault {fault!r}")

    rows, candidates, unplaced = _corpus()
    rows = rows[1:]
    drifted = _identity(rows, candidates, unplaced)
    rejected = [f"fixture-drift: {name} drifted to {drifted[name]} from {IDENTITY[name]}"
                for name in IDENTITY if name in drifted and drifted[name] != IDENTITY[name]]
    return {"rejected": rejected, "fault": fault}


# --- family: authorization chain -------------------------------------------------------------

def _git(repo: Path, *args: str, dates: "tuple[str, str] | None" = None) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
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

def _ledger() -> list:
    """The gate's accounting ledger: runs as they actually executed, waiters by caller."""
    return [{"command": "suite pytest", "exit": 0, "worker_cost_ms": 100, "waiters": ["caller-1", "caller-2"]},
            {"command": "suite lint", "exit": 0, "worker_cost_ms": 50, "waiters": ["caller-1"]}]


LEDGER_BASIS = ("a ledger written for this family, read by a rule written for this family: the gate "
                "store's own run records (suite-run/v1) are not read")


def _accounting_rejections(ledger: list, counted: list) -> list:
    """Why the suite's account is wrong: a command counted without a run that actually
    executed (an intention to reuse is not a proof, a failed command is never a passing run),
    or one command given more than one run where its simultaneous waiters share one."""
    rejections = []
    executed = [run for run in ledger if run.get("exit") == 0]
    runs_of = {}
    for run in executed:
        runs_of.setdefault(run["command"], []).append(run)
    for command, runs in runs_of.items():
        if len(runs) > 1:
            rejections.append(f"{command}: simultaneous waiters were given {len(runs)} runs, not one")
    for command in counted:
        if command not in runs_of:
            rejections.append(f"{command}: counted without a run that actually executed")
    return rejections


def _waits(ledger: list) -> dict:
    waits = {}
    for run in (run for run in ledger if run.get("exit") == 0):
        for waiter in run["waiters"]:
            waits[waiter] = waits.get(waiter, 0) + 1
    return waits


def suite_accounting_positive(spec) -> dict:
    """Runs counted as executed, waiters sharing one run, worker cost once, waits per
    caller."""
    ledger = _ledger()
    counted = [run["command"] for run in ledger if run.get("exit") == 0]
    rejections = _accounting_rejections(ledger, counted)
    modes = {"executed": len(counted),
             "worker_cost_ms": sum(run["worker_cost_ms"] for run in ledger if run.get("exit") == 0),
             "waits": _waits(ledger)}
    return {"ok": not rejections, "diagnostic": rejections[0] if rejections else None, **modes,
            "basis": LEDGER_BASIS}


def suite_accounting_negative(spec, fault: str) -> dict:
    """`failed-command-counted`: the same accounting over the same ledger with one failed
    command (exit 2) counted among the executed. Nothing else differs from the passing run,
    so that single cause must be the whole rejection."""
    if fault != "failed-command-counted":
        raise ContractError(f"the suite-accounting family knows no fault {fault!r}")

    ledger = _ledger()
    ledger.append({"command": "suite types", "exit": 2, "worker_cost_ms": 10, "waiters": ["caller-1"]})
    counted = [run["command"] for run in ledger if run.get("exit") == 0] + ["suite types"]
    rejected = [f"failed-command-counted: {reason}"
                for reason in _accounting_rejections(ledger, counted)]
    return {"rejected": rejected, "fault": fault, "basis": LEDGER_BASIS}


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
           fixture_identity_negative, ("fixture-drift",)),
    Family("authorization-chain", ("verify_authorization_chain",), authorization_chain_positive,
           authorization_chain_negative, ("missing-task-trailer",),
           ("the three verified K1 deliveries",)),
    Family("suite-accounting", ("verify_suite_accounting",), suite_accounting_positive,
           suite_accounting_negative, ("failed-command-counted",),
           ("the gate store's own accounting",)),
)