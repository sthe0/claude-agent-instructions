"""The OpenCode cost reader and the rows it fills.

Difficulty removed: an OpenCode run that reports no cost (a proxied model) was recorded as a task
that cost nothing, and a root's own session row leaves out its child sessions' usage, so a root's
tokens, cost and models read low. Every row writer of an OpenCode run takes its usage from
`lib/opencode_cost`: unknown is `UNKNOWN_COST` (None), never 0.

The OpenCode store these tests read is built from `fixtures/opencode_defects/p6_evidence.json`, an
extract of the P6 evidence of the mechanisms record the pin names (the `session_v2` columns, the
parent and child session rows, the model switch). The store the real OpenCode keeps is not available
to the suite; the extract is, and one test ties it to the pin by the record's hash. The
`session_message` table is built as a probe store lists it: the P6 record read per-message models over
OpenCode's serve HTTP API, not from sqlite, so its columns are not confirmed by P6 and the reader
treats a store without that table as one without models.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from lib import engine_session_binding, opencode_cost, opencode_env, opencode_spawn
from lib.telemetry import store as telemetry_store, sync as telemetry_sync
from opencode_probe import core, record
from test_host_launch import ENGINE, REPLY, SITE_KEY, STAND_IN, Rig, drive_one, model_of
from test_spawn_opencode import World

SCRIPTS = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "opencode_defects"
EXTRACT = json.loads((FIXTURES / "p6_evidence.json").read_text(encoding="utf-8"))
PARENT_ROW = EXTRACT["child_session"]["parent_row"]
CHILD_ROW = EXTRACT["child_session"]["child_rows"][0]
ROOT_ID, CHILD_ID = PARENT_ROW["id"], CHILD_ROW["id"]
MODEL_NAMES = {"m1": "model-b", "m2": "model-a"}
FIRST_USE_MODELS = ["stub/model-b", "model-a"]
STORED_COSTS = (0.5, 0.25)
TOKENS_SUMMED = {"input": 66, "output": 42, "reasoning": 0, "cache_read": 0, "cache_write": 0}
OPENCODE_VERSION = core.read_pin()["version"]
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


def sql(path: Path, statement: str, *params) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute(statement, params)
        con.commit()
    finally:
        con.close()


def build_foreign_store(data_home: Path, session_id: str) -> Path:
    """A store of another OpenCode whose `session_v2` lacks the cost and token columns."""
    path = data_home / opencode_cost.STORE_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    try:
        con.execute(f"create table {opencode_cost.USAGE_TABLE} (id text, parent_id text, model text)")
        con.execute(f"insert into {opencode_cost.USAGE_TABLE} values (?, null, ?)", (session_id, "{}"))
        con.commit()
    finally:
        con.close()
    return path


def tree_bytes(directory: Path) -> dict:
    return {str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(directory.rglob("*")) if p.is_file()}


class Machine(Rig):
    """A scratch machine (home, agent home, stand-in binaries) with the integration's data home, where
    the OpenCode store of a root launch lies, and the P6 record's missing list under the test's control.
    The caller's own `XDG_DATA_HOME` is another, empty directory: the user's plain OpenCode store."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        monkeypatch.setenv("AGENT_OPENCODE_HOME", str(tmp_path / "oc-integration"))
        self.data = opencode_cost.integration_data_home()
        self.foreign_data = tmp_path / "plain-opencode-data"
        self.foreign_data.mkdir()
        monkeypatch.setenv("XDG_DATA_HOME", str(self.foreign_data))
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
    from agentctl import cli_final, log_paths

    state = machine.root_state()
    surface = cost_surface or {}
    cli_final._write_quality_row({
        "ts": "2026-11-10T10:00:00+00:00", "task_id": state.task_id, "session": state.session_id, "quality": 4,
        "weight_class": "SUBSTANTIVE", "total_cost_usd": surface.get("total_cost_usd"),
        "spawn_count": surface.get("spawn_count", 0), "unpriced_spawns": surface.get("unpriced_spawns", 0),
        **cli_final._host_stamp_fields(state), **cli_final.opencode_usage_fields(state)})
    return json.loads(log_paths.TASK_QUALITY_LOG.read_text(encoding="utf-8").splitlines()[-1])


def telemetry_row(session: str = SESSION) -> sqlite3.Row:
    """The sessions row the sync files for a replayed session."""
    events = [{"event_id": f"{session}-s", "session_id": session, "kind": "session", "source_key": "test",
               "provenance": "live", "time": telemetry_sync._iso(dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc)),
               "child_session_id": None, "fields": '{"depth":0}'}]
    assert telemetry_store.insert_rows("events", events)["inserted"] == 1

    def offset(conn):
        conn.execute("INSERT INTO spool_offsets (spool, generation, byte_offset) VALUES (?, 'g', 1)", (session,))

    assert telemetry_store.transact(offset)["committed"] is True
    return resync(session)


def resync(session: str = SESSION) -> sqlite3.Row:
    """The sync files the session again, and its sessions row as the record now holds it."""
    assert telemetry_sync.materialize([session])["committed"] is True
    conn = telemetry_store.open_record()
    try:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session,)).fetchone()
    finally:
        conn.close()


def test_cost_reader_finds_the_launched_store_without_importing_the_launcher(tmp_path, monkeypatch):
    from lib import catalogue_key, opencode_launch

    integration = tmp_path / "integration with spaces"
    monkeypatch.setenv("AGENT_OPENCODE_HOME", str(integration))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "plain"))
    expected = Path(opencode_launch.xdg_roots(integration)["XDG_DATA_HOME"])
    assert opencode_cost.integration_data_home() == expected == integration / "data"

    # Shared fixtures import cost accounting. A launch dependency would put
    # the probe harness's home files into every mutation catalogue's key.
    imports = catalogue_key.import_closure(SCRIPTS.parent, "scripts/lib/opencode_cost.py")
    assert "scripts/lib/opencode_launch.py" not in imports
    assert "scripts/opencode_probe/isolated.py" not in imports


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
    from agentctl import cli_final, log_paths

    machine.write_root()
    row = write_quality_row(machine)
    assert (row["root_cost_usd"], row["tokens"], row["models"]) == (None, None, None)

    build_store(machine.data, costs=None)
    row = write_quality_row(machine)
    assert row["root_cost_usd"] is None
    assert row["tokens"] == TOKENS_SUMMED

    cli_final._write_quality_row({"session": "plain", "total_cost_usd": None})
    assert json.loads(log_paths.TASK_QUALITY_LOG.read_text(encoding="utf-8").splitlines()[-1])[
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
    assert write_quality_row(machine)["root_cost_usd"] == pytest.approx(root_priced)

    build_store(machine.data, child=False)
    assert opencode_cost.root_usage(SESSION, binds).cost == pytest.approx(STORED_COSTS[0]), \
        "a cost the store reports is kept, not re-priced"


def test_opencode_root_rows_carry_cost_tokens_models(machine):
    machine.write_root()
    build_store(machine.data)

    row = write_quality_row(machine)
    assert row["root_cost_usd"] == pytest.approx(sum(STORED_COSTS))
    assert row["total_cost_usd"] is None, "total_cost_usd keeps its meaning: the priced spawns, none here"
    assert row["tokens"] == TOKENS_SUMMED
    assert row["models"] == FIRST_USE_MODELS
    with_spawns = write_quality_row(machine, {"total_cost_usd": 1.0, "spawn_count": 1})
    assert (with_spawns["total_cost_usd"], with_spawns["root_cost_usd"]) == (1.0, pytest.approx(0.75))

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
    from agentctl import log_paths

    machine.p6_missing(*missing)
    machine.write_root()
    build_store(machine.data, costs=None)
    row = write_quality_row(machine)

    report = run_report(machine, log_paths.TASK_QUALITY_LOG)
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


def test_childs_own_engine_binding_is_not_an_opencode_session(machine, monkeypatch):
    when = dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc)
    drive = engine_session_binding.record_drive
    build_store(machine.data, [session_row("ses_c", cost=0.125)], child=False)

    drive("child-self", "child-self", when)
    drive("ses_c", "child-self", when)
    assert opencode_cost.spawn_session_ids("child-self", "spawner-p") == ["ses_c"]
    assert opencode_cost.spawn_usage("child-self", "spawner-p", home=machine.data).cost == pytest.approx(0.125)

    drive("child-only-self", "child-only-self", when)
    assert opencode_cost.spawn_session_ids("child-only-self", "spawner-p") == []
    assert opencode_cost.spawn_usage("child-only-self", "spawner-p", home=machine.data).cost is None

    drive("child:odd.self", "child:odd.self", when)
    assert opencode_cost.spawn_session_ids("child:odd.self", "spawner-p") == []


def test_models_are_spelled_with_the_provider_when_the_store_gives_one(machine):
    path = build_store(machine.data, child=False)
    sql(path, f"update {opencode_cost.MESSAGE_TABLE} set data = ? where type = ? and session_id = ?",
        json.dumps({"model": json.dumps({"id": "model-b", "providerID": "stub"})}), "assistant", ROOT_ID)
    assert opencode_cost.usage_of([ROOT_ID], home=machine.data, missing=frozenset()).models == ["stub/model-b"]
    sql(path, f"update {opencode_cost.MESSAGE_TABLE} set data = ? where type = ? and session_id = ?",
        json.dumps({"model": {"id": "model-b"}}), "assistant", ROOT_ID)
    assert opencode_cost.usage_of([ROOT_ID], home=machine.data, missing=frozenset()).models == ["model-b"]
    assert opencode_cost._model_id({"id": "model-b", "providerID": "stub"}) == "model-b"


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


def test_store_fixture_names_the_pinned_record():
    pinned = core.read_pin()["last_pass"]["mechanisms"]
    assert (EXTRACT["source"]["phase"], EXTRACT["source"]["case"], EXTRACT["source"]["status"]) == (
        "mechanisms", "P6", "pass")
    assert EXTRACT["source"]["run"] == pinned["run"], "the extract is of another record than the pin names"
    assert EXTRACT["source"]["record_sha256"] == pinned["record_sha256"], \
        "the extract is of another record than the pin names, or the pin was retaken: retake the extract"
    assert EXTRACT["missing"] == []


def test_store_fixture_schema_matches_the_extract(tmp_path):
    path = build_store(tmp_path)
    con = sqlite3.connect(path)
    try:
        built = {name: kind for _, name, kind, *_ in con.execute(f"pragma table_info({opencode_cost.USAGE_TABLE})")}
    finally:
        con.close()
    assert built == EXTRACT["store"]["columns"]
    for field in opencode_cost.TOKEN_FIELDS.values():
        assert field in built
    assert {"id", "parent_id", "cost", "model"} <= set(built)


def test_extract_values_are_those_of_the_pinned_record():
    """Without the `machine` fixture: its temporary HOME would hide the record and skip this check everywhere."""
    found = record.pinned_record(core.state_dir(), core.read_pin()["last_pass"]["mechanisms"])
    if found is None:
        pytest.skip("the pinned mechanisms record is not on this machine: the extract is checked against the "
                    "pin's hash only (test_store_fixture_names_the_pinned_record)")
    evidence = found[1]["cases"][opencode_cost.P6_CASE]["evidence"]
    assert evidence["store"]["columns"] == EXTRACT["store"]["columns"]
    assert evidence["missing"] == EXTRACT["missing"]
    assert evidence["model_switch"]["assistant_messages"] == EXTRACT["model_switch"]["assistant_messages"]
    recorded, extracted = evidence["child_session"], EXTRACT["child_session"]
    assert len(recorded["child_rows"]) == len(extracted["child_rows"])
    for full, kept in zip([recorded["parent_row"], *recorded["child_rows"]],
                          [extracted["parent_row"], *extracted["child_rows"]]):
        assert {name: full.get(name) for name in kept} == kept


# --- which store a row writer reads, and what a sync may overwrite -------------------------------


def test_row_writers_read_the_integration_store_not_the_callers(machine):
    machine.write_root()
    build_store(machine.data)
    assert list(machine.foreign_data.iterdir()) == []

    assert telemetry_row()["cost_usd"] == pytest.approx(sum(STORED_COSTS))
    assert write_quality_row(machine)["root_cost_usd"] == pytest.approx(sum(STORED_COSTS))
    assert list(machine.foreign_data.iterdir()) == [], "a row writer made a file in the caller's data directory"

    build_store(machine.foreign_data, costs=(99.0, 1.0))
    held = tree_bytes(machine.foreign_data)
    assert write_quality_row(machine)["root_cost_usd"] == pytest.approx(sum(STORED_COSTS)), \
        "the row took its figures from the store of the caller's XDG_DATA_HOME"
    assert tree_bytes(machine.foreign_data) == held, "a row writer opened the caller's store for writing"


def test_sync_reading_unknown_keeps_the_figures_the_row_holds(machine):
    machine.write_root()
    path = build_store(machine.data)
    first = telemetry_row()
    assert first["cost_usd"] == pytest.approx(sum(STORED_COSTS))
    assert json.loads(first["tokens"]) == TOKENS_SUMMED and json.loads(first["models"]) == FIRST_USE_MODELS

    path.unlink()
    again = resync()
    assert (again["cost_usd"], again["tokens"], again["models"]) == (first["cost_usd"], first["tokens"], first["models"]), \
        "a sync that read an unknown cost wrote NULL over the figures the row held"

    build_store(machine.data, costs=(1.0, 0.25))
    assert resync()["cost_usd"] == pytest.approx(1.25), "a known figure still replaces the held one"


# --- a store the reader does not recognise ---------------------------------------------------------


def test_foreign_schema_store_is_unknown_not_an_error(machine):
    machine.write_root()
    binds = machine.root_state().host_binds
    build_foreign_store(machine.data, ROOT_ID)
    assert opencode_cost.root_usage(SESSION, binds) == opencode_cost.UNKNOWN

    row = write_quality_row(machine)
    assert (row["root_cost_usd"], row["tokens"], row["models"]) == (None, None, None)
    assert telemetry_row()["cost_usd"] is None


def test_foreign_schema_single_call_still_writes_its_row(machine):
    machine.bind(via="harness")
    machine.single_call_stand_in(CHILD_ID)
    build_foreign_store(machine.single_call_data_home(), CHILD_ID)
    drive_one(SITE_KEY, "claude", machine)
    [row] = machine.ledger()
    assert row["outcome"] == "ok" and row["cost_usd"] is None
    assert '"cost_usd": null' in machine.ledger_text()


def test_store_without_message_table_has_no_models(machine):
    machine.write_root()
    binds = machine.root_state().host_binds
    path = build_store(machine.data)
    sql(path, f"drop table {opencode_cost.MESSAGE_TABLE}")
    usage = opencode_cost.root_usage(SESSION, binds)
    assert usage.models is None
    assert usage.cost == pytest.approx(sum(STORED_COSTS)) and usage.tokens == TOKENS_SUMMED


def test_null_token_column_is_unknown_for_that_field(machine):
    machine.write_root()
    binds = machine.root_state().host_binds
    path = build_store(machine.data)
    sql(path, f"update {opencode_cost.USAGE_TABLE} set tokens_input = null where id = ?", ROOT_ID)
    usage = opencode_cost.root_usage(SESSION, binds)
    assert usage.tokens == {**TOKENS_SUMMED, "input": None}
    assert usage.cost == pytest.approx(sum(STORED_COSTS))

    machine.prices("model-b", "model-a")
    path = build_store(machine.data, costs=None)
    sql(path, f"update {opencode_cost.USAGE_TABLE} set tokens_output = null where id = ?", ROOT_ID)
    assert opencode_cost.root_usage(SESSION, binds).cost is None, "a price over an unknown token count is no price"


def test_reader_leaves_a_wal_mode_store_untouched(machine):
    machine.write_root()
    binds = machine.root_state().host_binds
    path = build_store(machine.data)
    writer = sqlite3.connect(path)
    try:
        assert writer.execute("pragma journal_mode=wal").fetchone()[0] == "wal"
        writer.execute(f"update {opencode_cost.USAGE_TABLE} set cost = 0.5 where id = ?", (ROOT_ID,))
        writer.commit()
        listing = sorted(p.name for p in path.parent.iterdir())
        assert any(name.endswith("-wal") for name in listing), listing
        held = tree_bytes(path.parent)

        assert opencode_cost.root_usage(SESSION, binds).cost == pytest.approx(sum(STORED_COSTS))
        assert sorted(p.name for p in path.parent.iterdir()) == listing
        assert {k: v for k, v in tree_bytes(path.parent).items() if not k.endswith("-shm")} == \
            {k: v for k, v in held.items() if not k.endswith("-shm")}
    finally:
        writer.close()


# --- what the pinned mechanisms record says is missing ---------------------------------------------


class PinnedRecord:
    """A probe state directory under `tmp_path` holding one mechanisms record, and the pin naming it."""

    RUN = "20261126T124242Z"

    def __init__(self, tmp_path: Path, monkeypatch, evidence: "dict | None") -> None:
        from opencode_probe import record

        self.state = tmp_path / "probe-state"
        directory = self.state / "runs" / self.RUN
        directory.mkdir(parents=True)
        case = {"status": "pass"} if evidence is None else {"status": "pass", "evidence": evidence}
        self.path = record.write_record(directory, OPENCODE_VERSION, "mechanisms", "suite", {"P6": case})
        pin = {"last_pass": {"mechanisms": {"run": self.RUN, "record_sha256": record.file_sha256(self.path)}}}
        monkeypatch.setattr(core, "read_pin", lambda *a, **k: pin)


def test_p6_missing_reads_the_pinned_record(tmp_path, monkeypatch):
    pinned = PinnedRecord(tmp_path, monkeypatch, {"missing": ["tokens", "per-message-model"]})
    assert opencode_cost.p6_missing(pinned.state) == frozenset({"tokens", "per-message-model"})


def test_p6_missing_empty_list_is_nothing_missing(tmp_path, monkeypatch):
    pinned = PinnedRecord(tmp_path, monkeypatch, {"missing": []})
    assert opencode_cost.p6_missing(pinned.state) == frozenset()


def test_p6_missing_without_a_record_is_every_item(tmp_path, monkeypatch):
    empty = tmp_path / "no-record"
    (empty / "runs").mkdir(parents=True)
    monkeypatch.setattr(core, "read_pin", lambda *a, **k: {"last_pass": {"mechanisms": {
        "run": PinnedRecord.RUN, "record_sha256": "0" * 64}}})
    assert opencode_cost.p6_missing(empty) == frozenset(opencode_cost.P6_ITEMS)


def test_p6_missing_with_altered_record_or_no_evidence_is_every_item(tmp_path, monkeypatch):
    bare = PinnedRecord(tmp_path / "bare", monkeypatch, None)
    assert opencode_cost.p6_missing(bare.state) == frozenset(opencode_cost.P6_ITEMS)

    altered = PinnedRecord(tmp_path / "altered", monkeypatch, {"missing": []})
    altered.path.write_text(altered.path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert opencode_cost.p6_missing(altered.state) == frozenset(opencode_cost.P6_ITEMS)


# --- the cost keys of a task's quality row ---------------------------------------------------------


def test_task_cost_sums_root_and_spawn_parts():
    from lib.agent_report import host_comparison

    cost = host_comparison._task_cost
    assert cost([{"total_cost_usd": 2.0}], []) == 2.0, "a Claude row is its spawns' total, as before"
    assert cost([{"total_cost_usd": None}], []) is None
    root = {"root_cost_usd": 0.75, "total_cost_usd": 1.0, "spawn_count": 1}
    assert cost([root], []) == pytest.approx(1.75)
    assert cost([{**root, "total_cost_usd": None, "spawn_count": 0}], []) == pytest.approx(0.75), "it spawned nothing"
    assert cost([{**root, "total_cost_usd": None, "spawn_count": 2}], []) is None, "its spawns are unpriced"
    assert cost([{**root, "root_cost_usd": None}], []) is None, "its own usage is unknown"
    assert cost([{**root, "unpriced_spawns": 1}], []) is None
    assert cost([root, {**root, "root_cost_usd": None}], []) is None, "one unknown cycle makes the task unknown"


def test_opencode_root_and_spawn_costs_reach_host_comparison(machine):
    from agentctl import log_paths

    machine.write_root()
    build_store(machine.data)
    write_quality_row(machine, {"total_cost_usd": 1.0, "spawn_count": 1})

    figures = run_report(machine, log_paths.TASK_QUALITY_LOG)["groups"]["opencode"]["by_weight"]["SUBSTANTIVE"]
    assert figures["total_cost_usd"] == pytest.approx(1.75)
    assert (figures["cost_tasks"], figures["cost_unknown_tasks"]) == (1, 0)


# --- the real `resolve` and the real spawn writer ---------------------------------------------------


def test_resolve_of_an_opencode_session_writes_the_root_figures(machine, store, monkeypatch, venued_fixtures_dir):
    from agentctl import log_paths
    from test_resolve_solved_marker import _drive_to_resolved, _read_quality_rows

    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "opencode")
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST_VERSION", OPENCODE_VERSION)
    monkeypatch.setenv("AGENTCTL_HARNESS_SESSION_ID", ROOT_ID)
    for name in ("CLAUDE_CODE_SESSION_ID", "AGENTCTL_OWN_SESSION"):
        monkeypatch.delenv(name, raising=False)
    build_store(machine.data)
    engine_session_binding.record_drive(ROOT_ID, "res-oc", dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc))

    done = _drive_to_resolved(store, "res-oc", str(venued_fixtures_dir / "plan_two_stage.toml"))
    assert done.ok is True
    state = store.load("res-oc")
    assert state.runtime_host == "opencode" and [b["root_session_id"] for b in state.host_binds] == [ROOT_ID]

    [row] = [r for r in _read_quality_rows(log_paths.TASK_QUALITY_LOG) if r["session"] == "res-oc"]
    assert row["root_cost_usd"] == pytest.approx(sum(STORED_COSTS))
    assert row["tokens"] == TOKENS_SUMMED and row["models"] == FIRST_USE_MODELS
    assert row["total_cost_usd"] is None
    assert row["root_session_id"] == ROOT_ID and row["host"] == "opencode"


def test_spawn_row_carries_the_priced_usage_of_the_childs_session(tmp_path, monkeypatch):
    from test_spawn_opencode import load_spawner, spawner_argv

    world = World(tmp_path / "spawn-world")
    for key, value in world.env.items():
        monkeypatch.setenv(key, value)
    # Set first, so the undo also removes the marker the in-process spawner run binds in the environment.
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "")
    for name in ("AGENTCTL_RUNTIME_HOST", "CLAUDE_CODE_SESSION_ID", "AGENTCTL_HARNESS_SESSION_ID", "CLAUDE_CONFIG_DIR",
                 "AGENTCTL_ROOT_HOST", "AGENTCTL_ROOT_SESSION_ID", "AGENTCTL_OWN_SESSION", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    spawner = load_spawner()
    monkeypatch.setattr(spawner, "COST_LOG", world.home / ".local" / "log" / "claude-spawn-costs.jsonl")
    monkeypatch.setattr(spawner, "opencode_config_root_refusal", lambda: None)
    monkeypatch.setattr(opencode_cost, "p6_missing", lambda state=None: frozenset())
    monkeypatch.setattr(opencode_cost, "spawn_session_ids", lambda own, spawner_session: [CHILD_ID])
    # The child's data home is its own spawn directory, not the integration-wide one (a second spawn or
    # the root launch must never share its session store); pin the spawn id so the test can seed that
    # exact store ahead of the run.
    monkeypatch.setattr(opencode_spawn, "new_spawn_id", lambda: "spawn-1")
    layout = opencode_spawn.spawn_layout("spawn-1", world.integration)
    build_store(Path(layout.xdg["XDG_DATA_HOME"]))

    assert spawner.main(spawner_argv(world, "--session", "spawner-1")) == 0
    [row] = [r for r in world.ledger() if r.get("event") == "spawn"]
    assert row["cost_usd"] == pytest.approx(STORED_COSTS[1])
    assert row["models"] == [MODEL_NAMES[EXTRACT["model_switch"]["assistant_messages"][1]["model"]]]
    assert "tokens" not in row, "the spawn-cost log has no token field; the quality and telemetry rows carry tokens"
