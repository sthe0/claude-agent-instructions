"""telemetry-bench.py judges CPU time: the hook emission's and each command's verdict follows the
CPU figure and ignores a wall-clock figure far above the bound, which is printed beside it. The
timing source is injected; no test starts 1000 interpreters."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench = _load("telemetry-bench")


def _names() -> list:
    return [" ".join(verb) for verb in bench.SEQUENCE]


def _run(verb: tuple, cost, node=None, rows=()) -> dict:
    """One run as the bench reads it: its `cost`, the node it left the bench's session at
    (the node the command reaches unless given) and the spool `rows` it appended."""
    return {"cost": cost, "node": bench.REACHED[verb[0]] if node is None else node, "rows": list(rows)}


def _own_row(verb: tuple) -> dict:
    """The spool row a recording-on run of `verb` leaves when it did its work."""
    return {"kind": "command", "session_id": bench.BENCH_SESSION,
            "fields": {"command": verb[0], "outcome": "ok", "node_after": bench.REACHED[verb[0]]}}


def _fake(monkeypatch, hook, command_on, command_off=(0.0, 0.0, 0)):
    """hook_run returns `hook` and each command run costs `command_on` with recording on and
    `command_off` with it off, all as (CPU ms, wall ms, exit code). Every run is reported as one
    that did its work: the bench's session stands where the command leaves it, and a
    recording-on run appended its own row. The ambient switch (a session may run the suite with
    recording off) is dropped: the on side is decided by the env bench() builds, not by what
    the harness session carries. `hook` is the time every hook run answers, or a function that
    answers the time of each call by its environment."""
    def timed_run(verb, env, registered, base):
        on = env.get(bench.OFF_ENV) != "off"
        return _run(verb, command_on if on else command_off, rows=[_own_row(verb)] if on else ())
    monkeypatch.delenv(bench.OFF_ENV, raising=False)
    monkeypatch.setattr(bench, "hook_run", hook if callable(hook) else (lambda env: hook))
    monkeypatch.setattr(bench, "timed_run", timed_run)


def test_bench_judges_hook_cpu_time_not_wall_clock(monkeypatch):
    _fake(monkeypatch, hook=(15.0, 900.0), command_on=(1.0, 1.0, 0))
    result = bench.bench(5, 20, 20.0, 250.0)
    assert result["ok"] and result["failures"] == []
    assert result["clock"] == "cpu"
    assert (result["hook_p95_ms"], result["hook_wall_p95_ms"]) == (15.0, 900.0)
    _fake(monkeypatch, hook=(25.0, 1.0), command_on=(1.0, 1.0, 0))
    result = bench.bench(5, 20, 20.0, 250.0)
    assert not result["ok"]
    assert result["failures"] == ["hook emission p95 25.0 ms > 20.0 ms"]


def test_bench_judges_command_cpu_excess_not_wall_clock(monkeypatch):
    _fake(monkeypatch, hook=(1.0, 1.0), command_on=(110.0, 5000.0, 0), command_off=(100.0, 10.0, 0))
    result = bench.bench(1, 20, 20.0, 250.0)
    assert result["ok"]
    assert result["command_excess_p95_ms"] == dict.fromkeys(_names(), 10.0)
    assert result["command_excess_wall_p95_ms"] == dict.fromkeys(_names(), 4990.0)
    _fake(monkeypatch, hook=(1.0, 1.0), command_on=(400.0, 10.0, 0), command_off=(100.0, 10.0, 0))
    result = bench.bench(1, 20, 20.0, 250.0)
    assert not result["ok"] and len(result["failures"]) == 2


def test_bench_refuses_a_pair_whose_command_fails_on_either_side(monkeypatch):
    _fake(monkeypatch, hook=(1.0, 1.0), command_on=(1.0, 1.0, 0))
    _fake(monkeypatch, hook=(1.0, 1.0), command_on=(0.0, 0.0, 2), command_off=(0.0, 0.0, 0))
    result = bench.bench(1, 20, 20.0, 250.0)
    assert not result["ok"]
    assert result["command_excess_p95_ms"] == {} and result["command_excess_wall_p95_ms"] == {}
    assert result["failures"] == [f"{name}: '{name}' exited 2 on the recording-on side: not timed"
                                  for name in _names() for _ in range(20)]
    assert result["refused_pairs"] == dict.fromkeys(_names(), 20)


def test_every_command_of_the_sequence_exits_zero_when_run_on_a_fresh_registered_root(tmp_path):
    """Run for real, with recording off: on its own copy of the root the bench registers, each
    command of the sequence does its work and exits 0, as often as it is run, and leaves the
    bench's session at the node it reaches."""
    off = {**os.environ, bench.OFF_ENV: "off"}  # the children run with recording off
    registered = bench.registered_root(off, tmp_path)
    for verb in bench.SEQUENCE:
        for _ in range(2):
            root = bench.fresh(registered, tmp_path)
            assert bench.command_run(verb, off, root)[2] == 0, verb
            assert bench.node_in(root) == bench.REACHED[verb[0]], verb


def test_no_command_of_the_bench_acts_on_the_callers_session(monkeypatch, tmp_path):
    """A command run without a session of its own acts on the session the caller's
    environment names. Inside a harness session that command found no state in the bench's
    private roots, answered "(none)", exited 0 and was timed. Each command now names the
    bench's session: run for real on private paths, with the caller's session a sentinel,
    both sides leave the bench's session at the node the command reaches, only the
    recording-on run appends a row, and it is filed under the bench's session alone."""
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setenv("AGENTCTL_TELEMETRY_SPOOL", str(spool))
    monkeypatch.setenv("AGENTCTL_TELEMETRY_DB", str(tmp_path / "record.sqlite"))
    monkeypatch.setenv("AGENTCTL_METER", "off")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sentinel-of-the-caller")
    monkeypatch.setenv(bench.OFF_ENV, "off")
    off = dict(os.environ)
    on = {**off, bench.OFF_ENV: "on"}
    registered = bench.registered_root(off, tmp_path)
    for verb in bench.SEQUENCE:
        excess, failure = bench.pair_excess(verb, bench.timed_run(verb, on, registered, tmp_path),
                                            bench.timed_run(verb, off, registered, tmp_path))
        assert failure is None and excess is not None, verb
    streams = sorted(path.name for path in spool.iterdir())
    assert [name for name in streams if name.endswith(".jsonl")] == [f"{bench.BENCH_SESSION}.jsonl"]
    with open(spool / f"{bench.BENCH_SESSION}.jsonl", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    assert rows and {row["session_id"] for row in rows} == {bench.BENCH_SESSION}


def test_a_run_that_exited_zero_on_a_session_without_state_is_not_timed():
    """The run the bench once timed: the command exits 0 and reports "(none)" because the
    private root holds no state for the session it acted on."""
    run = {"cost": (5.0, 5.0, 0), "node": "(none)",
           "rows": [{"kind": "command", "session_id": "sentinel-of-the-caller",
                     "fields": {"command": "status", "outcome": "ok", "node_after": "(none)"}}]}
    excess, failure = bench.pair_excess(bench.SEQUENCE[0], run, run)
    assert excess is None
    assert failure == ("'status --session telemetry-bench' left the bench's session at '(none)', "
                       "not 'CLASSIFIED', on the recording-on side: not timed")


def test_a_recording_off_run_that_did_not_reach_the_node_is_not_timed():
    """No row is due with recording off, so the state file is what tells whether the command
    did its work: a run that exits 0 and leaves the session where it was is not timed."""
    verb = bench.SEQUENCE[1]
    off_run = _run(verb, (1.0, 1.0, 0), node=bench.REGISTERED_NODE)
    assert bench.pair_excess(verb, _run(verb, (5.0, 5.0, 0), rows=[_own_row(verb)]), off_run) == (
        None, "'classify --session telemetry-bench --title bench' left the bench's session at "
              "'CLASSIFIED', not 'ROUTED', on the recording-off side: not timed")


def test_a_pair_whose_recording_on_run_recorded_nothing_is_not_timed():
    """With no row on the recording-on side nothing of the recording was timed; a row on the
    recording-off side means the off side recorded as well."""
    verb = bench.SEQUENCE[1]
    good = _run(verb, (1.0, 1.0, 0))
    name = " ".join(verb)
    recorded_on = _run(verb, (5.0, 5.0, 0))
    assert bench.pair_excess(verb, recorded_on, good) == (
        None, f"'{name}' appended 0 command row(s) of its own at 'ROUTED' and 0 of another run "
              "with recording on, where 1 and 0 are due: not timed")
    row = {**_own_row(verb), "fields": {**_own_row(verb)["fields"], "node_after": "PLAN_READY"}}
    assert bench.pair_excess(verb, _run(verb, (5.0, 5.0, 0), rows=[row]), good)[0] is None
    assert bench.pair_excess(verb, _run(verb, (5.0, 5.0, 0), rows=[_own_row(verb)]),
                             _run(verb, (1.0, 1.0, 0), rows=[_own_row(verb)])) == (
        None, f"'{name}' appended 1 row(s) with recording off: not timed")
    # the row a second command leaves beside the first is not a row of this command's own
    other = {**_own_row(verb), "fields": {**_own_row(verb)["fields"], "command": "status"}}
    assert bench.pair_excess(verb, _run(verb, (5.0, 5.0, 0), rows=[_own_row(verb), other]), good)[0] is None
    # a transition beside the command's own row is what a node change records
    transition = {"kind": "transition", "session_id": bench.BENCH_SESSION, "fields": {}}
    assert bench.pair_excess(verb, _run(verb, (5.0, 5.0, 0), rows=[_own_row(verb), transition]),
                             good) == (4.0, None)


def test_every_command_of_the_sequence_names_the_bench_session():
    for verb in bench.SEQUENCE + (bench.REGISTER,):
        assert verb[verb.index("--session") + 1] == bench.BENCH_SESSION, verb
    assert sorted(bench.REACHED) == sorted(verb[0] for verb in bench.SEQUENCE)


def test_a_command_does_no_work_on_the_state_an_earlier_run_left(tmp_path):
    """Why every run gets a copy of its own: on the state an earlier run left, the command
    that moved it exits nonzero, and a pair of such runs would be refused, not timed."""
    off = {**os.environ, bench.OFF_ENV: "off"}
    registered = bench.registered_root(off, tmp_path)
    moved = bench.fresh(registered, tmp_path)
    classify = bench.SEQUENCE[1]
    assert bench.command_run(classify, off, moved)[2] == 0
    assert bench.command_run(classify, off, moved)[2] != 0
    assert bench.command_run(classify, off, bench.fresh(registered, tmp_path))[2] == 0


def test_a_session_that_cannot_be_registered_refuses_the_run_before_any_pair(monkeypatch, capsys):
    """No registered session means no command has a target: the run is refused, and no pair
    is timed that would measure a command without work."""
    monkeypatch.setenv(bench.OFF_ENV, "on")  # recording is on around it; nothing real runs below
    monkeypatch.setattr(bench, "hook_run", lambda env: (1.0, 1.0))
    asked = []
    monkeypatch.setattr(bench, "command_run", lambda verb, env, root: (
        asked.append(verb) or (0.0, 0.0, 1 if verb == bench.REGISTER else 0)))
    assert bench.main(["--hook-runs", "1", "--pairs", "20"]) == 2
    assert (f"the bench's session could not be registered in a private state root "
            f"({' '.join(bench.REGISTER)} exited 1 and left the session at None, not "
            f"{bench.REGISTERED_NODE!r}): no command then has a target") in capsys.readouterr().err
    assert asked == [bench.REGISTER]


def test_bench_default_hook_bound_is_20_ms_cpu(monkeypatch, capsys):
    _fake(monkeypatch, hook=(19.0, 500.0), command_on=(1.0, 1.0, 0))
    assert bench.main(["--hook-runs", "1"]) == 0
    _fake(monkeypatch, hook=(21.0, 1.0), command_on=(1.0, 1.0, 0))
    assert bench.main(["--hook-runs", "1"]) == 1
    assert '"clock": "cpu"' in capsys.readouterr().out


def test_bench_refuses_an_environment_with_recording_off(monkeypatch, capsys):
    """With recording off around it, the bench would time recording off against recording off
    and pass on a difference that is not the recording's. It refuses before the first run."""
    runs = []
    monkeypatch.setattr(bench, "hook_run", lambda env: runs.append("hook") or (1.0, 1.0))
    real = bench.command_run  # the registration runs for real, with recording off
    monkeypatch.setattr(bench, "command_run", lambda verb, env, root: runs.append(verb) or real(verb, env, root))
    monkeypatch.setattr(bench, "timed_run", lambda verb, env, registered, base: runs.append(verb) or _run(
        verb, (1.0, 1.0, 0), rows=[_own_row(verb)] if env.get(bench.OFF_ENV) != "off" else ()))
    monkeypatch.setenv(bench.OFF_ENV, "off")
    with pytest.raises(ValueError, match="recording is off in this environment"):
        bench.bench(1, 20, 20.0, 250.0)
    assert bench.main(["--hook-runs", "1"]) == 2
    assert "recording is off in this environment (AGENTCTL_TELEMETRY=off)" in capsys.readouterr().err
    assert runs == []
    monkeypatch.setenv(bench.OFF_ENV, "on")
    assert bench.bench(1, 20, 20.0, 250.0)["ok"]
    assert len(runs) == 1 + 1 + 2 * len(bench.SEQUENCE) * 20  # a hook run, the registration, the pairs

def test_hook_snippet_reports_cpu_then_wall(monkeypatch):
    """The child prints its CPU time first and its elapsed time second."""
    class Done:
        stdout = "noise\n12.5 40.0 True\n"
        returncode = 0
    monkeypatch.setattr(bench.subprocess, "run", lambda *a, **k: Done())
    assert bench.hook_run({}) == (12.5, 40.0)
    Done.stdout = ""
    assert bench.hook_run({}) == (float("inf"), float("inf"))
    assert "process_time" in bench.EMIT_SNIPPET


def test_hook_snippet_says_whether_it_appended():
    """The snippet the hook runs prints whether the emitter appended a line, after the two times."""
    assert "e is not None" in bench.EMIT_SNIPPET


def test_a_hook_child_whose_emitter_appended_nothing_is_not_timed(monkeypatch):
    """The emitter answers None when it appended no line and never raises. A time measured around
    such a call is not the time of an emission."""
    class Done:
        stdout = "12.5 40.0 None\n"
        returncode = 0
    monkeypatch.setattr(bench.subprocess, "run", lambda *a, **k: Done())
    assert bench.hook_run({}) == (float("inf"), float("inf"))


def test_a_hook_child_that_failed_is_not_timed_though_it_printed_a_time(monkeypatch):
    """The interpreter that emits may print its time and then fail. What it printed is not the
    time of an emission: the failed child answers no time, as one that printed none does."""
    class Done:
        stdout = "noise\n12.5 40.0 True\n"
        returncode = 2
    monkeypatch.setattr(bench.subprocess, "run", lambda *a, **k: Done())
    assert bench.hook_run({}) == (float("inf"), float("inf"))


def test_bench_fails_when_one_hook_emission_of_many_gave_no_time(monkeypatch):
    """One emission in a thousand is not in the 95th percentile. A verdict that reads the
    percentile alone passes over it, so each emission that gave no time fails the run."""
    calls = []

    def hook(env):
        calls.append(env)
        return (float("inf"), float("inf")) if len(calls) == 500 else (2.0, 3.0)
    _fake(monkeypatch, hook=hook, command_on=(1.0, 1.0, 0))
    result = bench.bench(1000, 20, 20.0, 250.0)
    assert (result["hook_p95_ms"], result["ok"]) == (2.0, False)
    assert result["failures"] == ["1 of the 1000 hook emission(s) gave no time"]
    # The fault is placed again, so that the run the command makes has its own emission without a time.
    calls.clear()
    assert bench.main(["--hook-runs", "1000"]) == 1
