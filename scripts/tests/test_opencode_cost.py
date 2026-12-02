"""The OpenCode cost reader and the rows it fills.

Difficulty removed: an OpenCode run that reports no cost (a proxied model) was recorded as a task
that cost nothing, and a root's own session row leaves out its child sessions' usage, so a root's
tokens, cost and models read low. Every row writer of an OpenCode run takes its usage from
`lib/opencode_cost`: unknown is `UNKNOWN_COST` (None), never 0.

The OpenCode store these tests read is built from `fixtures/opencode_defects/p6_evidence.json`, an
extract of the P6 evidence of the mechanisms record the pin names (the `session_v2` columns, the
parent and child session rows, the model switch). The store the real OpenCode keeps is not available
to the suite; the extract is, and one test ties it to the pin. The `session_message` table is built
as the pinned OpenCode's store lists it (P6 names the table, not its columns).
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from lib import engine_session_binding, opencode_cost, opencode_env
from lib.telemetry import store as telemetry_store, sync as telemetry_sync
from test_host_launch import ENGINE, REPLY, SITE_KEY, STAND_IN, Rig, drive_one, model_of
from test_spawn_opencode import World

SCRIPTS = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "opencode_defects"
EXTRACT = json.loads((FIXTURES / "p6_evidence.json").read_text(encoding="utf-8"))
PARENT_ROW = EXTRACT["child_session"]["parent_row"]
CHILD_ROW = EXTRACT["child_session"]["child_rows"][0]
ROOT_ID, CHILD_ID = PARENT_ROW["id"], CHILD_ROW["id"]
MODEL_NAMES = {"m1": "model-b", "m2": "model-a"}
FIRST_USE_MODELS = ["model-b", "model-a"]
STORED_COSTS = (0.5, 0.25)
TOKENS_SUMMED = {"input": 66, "output": 42, "reasoning": 0, "cache_read": 0, "cache_write": 0}
OPENCODE_VERSION = "2.3.2"
SESSION = "root-eng"
NOW = "2026-11-20T00:00:00Z"
PRICED = {"input_per_mtok": 1_000_000.0, "output_per_mtok": 2_000_000.0}
MESSAGE_DDL = ("create table session_message (id text primary key, session_id text not null, type text not null, "
               "seq integer not null, time_created integer not null, time_updated integer not null, "
               "data text not null)")


def ns(**kw):
    return Namespace(**kw)


# --- the OpenCode store, built from the P6 extract -----------------------------------------------


def _renamed(source: dict, cost: "float | None") -> dict:
    row = dict(source)
    model = json.loads(row["model"])
    row["model"] = json.dumps({**model, "id": MODEL_NAMES[model["id"]]}, separators=(",", ":"))
    if cost is not None:
        row["cost"] = cost
    return row


def build_store(data_home: Path, rows: "list[dict] | None" = None, *, costs: "tuple | None" = STORED_COSTS,
                child: bool = True) -> Path:
    """The store under `data_home`: the P6 session rows (cost taken from `costs`, the extract's own
    zero when None) and `rows` beside them, plus the assistant messages of the extract's model
    switch and a user message naming a model no session used."""
    path = data_home / opencode_cost.STORE_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    columns = EXTRACT["store"]["columns"]
    con = sqlite3.connect(path)
    try:
        con.execute(f"create table {opencode_cost.USAGE_TABLE} ("
                    + ", ".join(f"{name} {kind}" for name, kind in columns.items()) + ")")
        con.execute(MESSAGE_DDL)
        sessions = [_renamed(PARENT_ROW, None if costs is None else costs[0])]
        if child:
            sessions.append(_renamed(CHILD_ROW, None if costs is None else costs[1]))
        for row in sessions + list(rows or []):
            names = list(row)
            con.execute(f"insert into {opencode_cost.USAGE_TABLE} ({', '.join(names)}) "
                        f"values ({', '.join('?' for _ in names)})", [row[n] for n in names])
        first, second = EXTRACT["model_switch"]["assistant_messages"]
        messages = [
            ("msg_user", ROOT_ID, "user", 0, first["time_created"] - 1000, {"model": {"id": "ghost-model"}}),
            (first["id"], ROOT_ID, "assistant", 1, first["time_created"],
             {"model": {"id": MODEL_NAMES[first["model"]], "providerID": "stub"}}),
        ]
        if child:
            messages.append((second["id"], CHILD_ID, "assistant", 1, second["time_created"],
                             {"model": MODEL_NAMES[second["model"]]}))
        for message in messages:
            con.execute(f"insert into {opencode_cost.MESSAGE_TABLE} values (?, ?, ?, ?, ?, ?, ?)",
                        (*message[:5], message[4], json.dumps(message[5])))
        con.commit()
    finally:
        con.close()
    return path


def session_row(session_id: str, *, cost: float, model: str = "model-b", parent_id: "str | None" = None,
                tokens: "tuple[int, int]" = (10, 5)) -> dict:
    return {"id": session_id, "parent_id": parent_id, "model": json.dumps({"id": model, "providerID": "stub"}),
            "cost": cost, "tokens_input": tokens[0], "tokens_output": tokens[1], "tokens_reasoning": 0,
            "tokens_cache_read": 0, "tokens_cache_write": 0, "time_created": 1795698022744}


class Machine(Rig):
    """A scratch machine (home, agent home, stand-in binaries) with a data home for the OpenCode
    store, and the P6 record's missing list under the test's control."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.data = tmp_path / "data"
        monkeypatch.setenv("XDG_DATA_HOME", str(self.data))
        self.missing: frozenset = frozenset()
        monkeypatch.setattr(opencode_cost, "p6_missing", lambda state=None: self.missing)
        self.state_dir = self.agent_home / "agentctl" / "state"
        self.state_dir.mkdir(parents=True)

    def p6_missing(self, *items: str) -> None:
        self.missing = frozenset(items)

    def write_root(self, session: str = SESSION, *, harness_ids: tuple = (ROOT_ID,), task: str = "t1") -> None:
        """An OpenCode-driven engine session: its state file with one bind per harness id, and the binding
        file each harness id keeps."""
        binds = [{"root_session_id": h, "host": "opencode", "harness_version": OPENCODE_VERSION,
                  "bound_at": "2026-11-10T09:00:00+00:00"} for h in harness_ids]
        state = {"session_id": session, "task_id": task, "runtime_host": "opencode", "host_binds": binds,
                 "schema_version": 63}
        (self.state_dir / f"{session}.json").write_text(json.dumps(state), encoding="utf-8")
        for harness in harness_ids:
            engine_session_binding.record_drive(harness, session, dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc))

    def root_state(self, session: str = SESSION):
        from agentctl.state import SessionState

        data = json.loads((self.state_dir / f"{session}.json").read_text(encoding="utf-8"))
        state = SessionState(session_id=session, task_id=data["task_id"])
        state.runtime_host = "opencode"
        state.host_binds = data["host_binds"]
        state.harness_version = OPENCODE_VERSION
        return state

    def prices(self, *models: str) -> None:
        text = "".join(
            f'[models."{m}"]\n' + "".join(f"{k} = {v}\n" for k, v in PRICED.items()) for m in models)
        (self.agent_home / opencode_cost.PRICES_NAME).write_text(text, encoding="utf-8")

    def single_call_stand_in(self, session_id: str) -> None:
        """The `opencode` stand-in with the session id the real event stream carries."""
        source = STAND_IN.format(python=sys.executable, reply=REPLY).replace(
            '{"type": "text", "part"', '{"type": "text", "sessionID": os.environ.get("STAND_IN_SESSION", ""), "part"')
        assert "STAND_IN_SESSION" in source
        (self.bin / "opencode").write_text(source, encoding="utf-8")
        self.monkeypatch.setenv("STAND_IN_SESSION", session_id)

    def single_call_data_home(self) -> Path:
        return Path(opencode_env.run_kwargs()["env"]["XDG_DATA_HOME"])


@pytest.fixture
def machine(tmp_path, monkeypatch):
    return Machine(tmp_path, monkeypatch)


# --- the rows an OpenCode root writes --------------------------------------------------------------


def write_quality_row(machine: Machine, cost_surface: "dict | None" = None) -> dict:
    """One quality row as `resolve` assembles it for an OpenCode root: the host stamp, then the
    reader's cost, tokens and models, through the real writer."""
    from agentctl import cli_final

    state = machine.root_state()
    surface = cost_surface or {}
    cli_final._write_quality_row({
        "ts": "2026-11-10T10:00:00+00:00", "task_id": state.task_id, "session": state.session_id, "quality": 4,
        "weight_class": "SUBSTANTIVE", "total_cost_usd": surface.get("total_cost_usd"),
        **cli_final._host_stamp_fields(state), **cli_final.opencode_usage_fields(state, surface)})
    return json.loads(cli_final.TASK_QUALITY_LOG.read_text(encoding="utf-8").splitlines()[-1])


def telemetry_row(session: str = SESSION) -> sqlite3.Row:
    """The sessions row the sync files for a replayed session."""
    events = [{"event_id": f"{session}-s", "session_id": session, "kind": "session", "source_key": "test",
               "provenance": "live", "time": telemetry_sync._iso(dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc)),
               "child_session_id": None, "fields": '{"depth":0}'}]
    assert telemetry_store.insert_rows("events", events)["inserted"] == 1

    def offset(conn):
        conn.execute("INSERT INTO spool_offsets (spool, generation, byte_offset) VALUES (?, 'g', 1)", (session,))

    assert telemetry_store.transact(offset)["committed"] is True
    assert telemetry_sync.materialize([session])["committed"] is True
    conn = telemetry_store.open_record()
    try:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session,)).fetchone()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _patient_telemetry_store(monkeypatch):
    monkeypatch.setattr(telemetry_store, "DEADLINE_S", 30.0)


def test_missing_cost_is_unknown_not_zero(machine, tmp_path):
    machine.bind(via="harness")
    drive_one(SITE_KEY, "claude", machine)
    [call_row] = machine.ledger()
    assert call_row["outcome"] == "ok" and call_row["cost_usd"] is None
    assert '"cost_usd": null' in machine.ledger_text()

    world = World(tmp_path / "spawn-world")
    done = world.spawn("developer")
    assert done.returncode == 0, f"rc={done.returncode} stderr={done.stderr[-600:]!r}"
    [spawned] = [r for r in world.ledger() if r.get("event") == "spawn"]
    assert spawned["cost_usd"] is None

    refused_world = World(tmp_path / "refused-world", shim=False)
    assert refused_world.spawn("developer").returncode != 0
    [refused] = [r for r in refused_world.ledger() if r.get("event") == "refused"]
    assert refused["cost_usd"] is None


def test_root_quality_row_unknown_cost_null(machine):
    from agentctl import cli_final

    machine.write_root()
    row = write_quality_row(machine)
    assert (row["total_cost_usd"], row["tokens"], row["models"]) == (None, None, None)

    build_store(machine.data, costs=None)
    row = write_quality_row(machine)
    assert row["total_cost_usd"] is None
    assert row["tokens"] == TOKENS_SUMMED

    cli_final._write_quality_row({"session": "plain", "total_cost_usd": None})
    assert json.loads(cli_final.TASK_QUALITY_LOG.read_text(encoding="utf-8").splitlines()[-1])[
        "total_cost_usd"] is None


def test_root_telemetry_row_unknown_cost_null(machine):
    machine.write_root()
    build_store(machine.data, costs=None)
    row = telemetry_row()
    assert row["host"] == "opencode"
    assert row["cost_usd"] is None


def test_priced_row_overrides_unknown(machine):
    machine.write_root()
    binds = machine.root_state().host_binds
    machine.prices("model-b", "model-a")

    root_priced = PARENT_ROW["tokens_input"] * 1.0 + PARENT_ROW["tokens_output"] * 2.0

    build_store(machine.data, costs=None, child=False)
    usage = opencode_cost.root_usage(SESSION, binds)
    assert usage.cost == pytest.approx(root_priced)
    assert write_quality_row(machine)["total_cost_usd"] == pytest.approx(root_priced)

    build_store(machine.data, child=False)
    assert opencode_cost.root_usage(SESSION, binds).cost == pytest.approx(STORED_COSTS[0]), \
        "a cost the store reports is kept, not re-priced"


def test_opencode_root_rows_carry_cost_tokens_models(machine):
    machine.write_root()
    build_store(machine.data)

    row = write_quality_row(machine)
    assert row["total_cost_usd"] == pytest.approx(sum(STORED_COSTS))
    assert row["tokens"] == TOKENS_SUMMED
    assert row["models"] == FIRST_USE_MODELS
    assert write_quality_row(machine, {"total_cost_usd": 1.0})["total_cost_usd"] == pytest.approx(1.75)

    stored = telemetry_row()
    assert stored["cost_usd"] == pytest.approx(sum(STORED_COSTS))
    assert json.loads(stored["tokens"]) == TOKENS_SUMMED
    assert json.loads(stored["models"]) == FIRST_USE_MODELS


def run_report(machine: Machine, quality: Path) -> dict:
    config = machine.tmp / "config.md"
    config.write_text("| `telemetry-abandon-window-days` | `7` | window |\n", encoding="utf-8")
    spawns = machine.tmp / "spawns.jsonl"
    spawns.write_text("", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, str(SCRIPTS / "agent-report.py"), "host-comparison", "--json", "--quality-log", str(quality),
         "--spawn-log", str(spawns), "--state-dir", str(machine.state_dir), "--config", str(config), "--now", NOW],
        capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _root_rows_reach_host_comparison(machine, missing):
    from agentctl import cli_final

    machine.p6_missing(*missing)
    machine.write_root()
    build_store(machine.data, costs=None)
    row = write_quality_row(machine)

    report = run_report(machine, cli_final.TASK_QUALITY_LOG)
    assert list(report["groups"]) == ["opencode"]
    group = report["groups"]["opencode"]
    assert group["tasks"] == 1
    figures = group["by_weight"]["SUBSTANTIVE"]
    assert figures["total_cost_usd"] is None, "a proxied model's zero cost was reported as a price"
    assert (figures["cost_tasks"], figures["cost_unknown_tasks"]) == (0, 1)
    if missing:
        assert row["tokens"] is None and row["models"] is None
        assert group["models"] == []
    else:
        assert row["tokens"] == TOKENS_SUMMED and row["models"] == FIRST_USE_MODELS
        assert group["models"] == FIRST_USE_MODELS


def test_opencode_root_rows_reach_host_comparison(machine):
    _root_rows_reach_host_comparison(machine, ())


def test_opencode_root_rows_reach_host_comparison_child_session_missing(machine):
    _root_rows_reach_host_comparison(machine, ("child-session",))


def test_child_sessions_summed_into_root(machine):
    machine.write_root()
    binds = machine.root_state().host_binds
    build_store(machine.data)
    usage = opencode_cost.root_usage(SESSION, binds)
    assert usage.cost == pytest.approx(sum(STORED_COSTS))
    assert usage.tokens == TOKENS_SUMMED
    assert usage.models == FIRST_USE_MODELS, "models in the order the sessions first used them"

    machine.p6_missing("child-session")
    build_store(machine.data, child=False)
    alone = opencode_cost.root_usage(SESSION, binds)
    assert (alone.cost, alone.tokens, alone.models) == (None, None, None)


def test_single_call_row_carries_session(machine):
    from test_host_launch import HARNESS_SESSION

    machine.bind(via="harness")
    machine.single_call_stand_in(CHILD_ID)
    build_store(machine.single_call_data_home())
    drive_one(SITE_KEY, "claude", machine)
    [call] = machine.calls()
    [row] = machine.ledger()
    assert row["cost_usd"] == pytest.approx(STORED_COSTS[1])
    assert row["session"] == ENGINE and row["root_session_id"] == HARNESS_SESSION
    assert row["models"] == [model_of(call)]


def test_reader_resolves_session_from_binding_file(machine, monkeypatch):
    from agentctl import cli, store as store_module
    from lib import host_stamp

    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "opencode")
    monkeypatch.setenv(host_stamp.HARNESS_VERSION_ENV, OPENCODE_VERSION)
    build_store(machine.data, [session_row("ses_root", cost=0.5), session_row("ses_c", cost=0.125),
                               session_row("ses_p", cost=0.5), session_row("ses_x", cost=0.0625)], child=False)

    def run_start(harness: str, session: str) -> None:
        """The binding file as an agentctl command run under an OpenCode session id writes it."""
        monkeypatch.setenv("AGENTCTL_HARNESS_SESSION_ID", harness)
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude-ambient")
        assert engine_session_binding.harness_session_id() == harness
        assert cli.main(["start", "--session", session, "--task", f"task-{session}", "--goal", "g",
                         "--done-criterion", "dc"]) == 0

    run_start("ses_root", SESSION)
    state = store_module.FileStateStore(None).load(SESSION)
    assert opencode_cost.root_session_ids(SESSION, state.host_binds) == ["ses_root"]
    assert opencode_cost.root_usage(SESSION, state.host_binds).cost == pytest.approx(0.5)

    run_start("ses_c", "child-u")
    assert engine_session_binding.harness_sessions_driving("child-u") == ["ses_c"]
    assert opencode_cost.spawn_usage("child-u", "spawner-p", home=machine.data).cost == pytest.approx(0.125)

    when = dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc)
    drive = engine_session_binding.record_drive
    assert opencode_cost.spawn_usage("child-unbound", "spawner-p", home=machine.data).cost is None

    drive("ses_p", "spawner-p", when)
    drive("ses_p", "child-both", when)
    drive("ses_c", "child-both", when)
    assert opencode_cost.spawn_usage("child-both", "spawner-p", home=machine.data).cost == pytest.approx(0.125)

    drive("ses_p", "child-spawner-only", when)
    assert opencode_cost.spawn_usage("child-spawner-only", "spawner-p", home=machine.data).cost is None

    drive("ses_c", "child-two", when)
    drive("ses_x", "child-two", when)
    two = opencode_cost.spawn_usage("child-two", "spawner-p", home=machine.data)
    assert (two.cost, two.tokens, two.models) == (None, None, None), "two candidate sessions are never summed or picked"

    foreign = {"root_session_id": "claude-1", "host": "claude"}
    ordered = [{"root_session_id": "ses_b", "host": "opencode"}, {"root_session_id": "ses_a", "host": "opencode"}]
    for harness in ("claude-1", "ses_a", "ses_b"):
        drive(harness, "mixed-e", when)
    assert opencode_cost.root_session_ids("mixed-e", [foreign, *ordered]) == ["ses_b", "ses_a"]


ABSENT_NULLS = {
    "store": ({"cost", "tokens", "models"}, {"cost", "tokens", "models"}),
    "schema": ({"cost", "tokens", "models"}, {"cost", "tokens", "models"}),
    "tokens": ({"tokens"}, {"tokens"}),
    "per-message-model": ({"models"}, {"models"}),
    "child-session": ({"cost", "tokens", "models"}, set()),
}


def test_every_p6_item_is_covered():
    assert set(ABSENT_NULLS) == set(opencode_cost.P6_ITEMS)


@pytest.mark.parametrize("item", opencode_cost.P6_ITEMS)
def test_p6_absent_fields_null_not_zero(machine, item):
    machine.p6_missing(item)
    machine.write_root()
    binds = machine.root_state().host_binds
    build_store(machine.data)
    when = dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc)
    engine_session_binding.record_drive(CHILD_ID, "child-u", when)
    engine_session_binding.record_drive("ses_p", "spawner-p", when)
    root_nulls, spawn_nulls = ABSENT_NULLS[item]

    for label, usage, nulls in (
            ("root", opencode_cost.root_usage(SESSION, binds), root_nulls),
            ("spawn", opencode_cost.spawn_usage("child-u", "spawner-p", home=machine.data), spawn_nulls)):
        for field in ("cost", "tokens", "models"):
            value = getattr(usage, field)
            assert (value is None) == (field in nulls), f"{label} {field} with `{item}` missing: {value!r}"
            assert value != 0, f"{label} {field} with `{item}` missing was recorded as a zero"

    machine.bind(via="harness")
    machine.single_call_stand_in(CHILD_ID)
    build_store(machine.single_call_data_home())
    drive_one(SITE_KEY, "claude", machine)
    [call] = machine.calls()
    [row] = machine.ledger()
    assert (row["cost_usd"] is None) == (item in ("store", "schema")), row
    assert row["models"] == [model_of(call)], "a single call's models are the seam's, whatever the store lacks"


def test_store_fixture_schema_matches_p6_record(machine):
    from opencode_probe import core, record

    pinned = core.read_pin()["last_pass"]["mechanisms"]
    assert (EXTRACT["source"]["phase"], EXTRACT["source"]["case"], EXTRACT["source"]["status"]) == (
        "mechanisms", "P6", "pass")
    assert EXTRACT["source"]["run"] == pinned["run"], "the extract is of another record than the pin names"
    assert EXTRACT["missing"] == []

    path = build_store(machine.data)
    con = sqlite3.connect(path)
    try:
        built = {name: kind for _, name, kind, *_ in con.execute(f"pragma table_info({opencode_cost.USAGE_TABLE})")}
    finally:
        con.close()
    assert built == EXTRACT["store"]["columns"]
    for field in opencode_cost.TOKEN_FIELDS.values():
        assert field in built
    assert {"id", "parent_id", "cost", "model"} <= set(built)

    found = record.pinned_record(core.state_dir(), pinned)
    if found is not None:
        evidence = found[1]["cases"][opencode_cost.P6_CASE]["evidence"]
        assert evidence["store"]["columns"] == built
        assert evidence["missing"] == EXTRACT["missing"]
        assert evidence["child_session"]["parent_row"]["id"] == ROOT_ID
