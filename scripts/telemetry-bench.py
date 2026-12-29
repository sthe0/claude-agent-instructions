#!/usr/bin/env python3
"""Benchmark what recording costs: hook emission and the command-path excess, in CPU time.

  telemetry-bench.py [--hook-runs N] [--pairs R] [--hook-bound-ms 20] [--command-bound-ms 250]

The clock is CPU time, not wall-clock time: on a loaded machine the wall-clock time of a fresh
interpreter measures the queue for a CPU, not the code (on 2026-11-21/22 the wall-clock hook p95
read 43-97 ms at load 11-16 on 12 CPUs while the CPU time of the same code stayed about 15 ms).
Each wall-clock p95 is printed beside its CPU figure and judges nothing; the output carries
"clock": "cpu". The price: CPU time does not count blocking waits (the spool flock, the store's
busy_timeout, fsync), so a regression that makes the hook wait passes the CPU bound. Waits are
not judged here; read them in hook_wall_p95_ms, and judge lock contention with
`telemetry.py check-latency --lock-contention-from-landing/--lock-contention-until-landing`.

Hook emission: N fresh interpreters each import the emitter and emit one event; the p95 of that
child's own CPU time (time.process_time around the import and the emit) must stay within
--hook-bound-ms. A child that failed or appended no line gives no time, and each such emission
fails the run: one emission in a thousand is below the p95, which alone would let it through.
Commands: for each command of the synthetic sequence, R paired runs, one with
recording on and one with AGENTCTL_TELEMETRY=off, each timed by the user+system CPU time of the
child (resource.getrusage(RUSAGE_CHILDREN) before and after); the p95 (nearest rank) of the
per-pair excess must stay within --command-bound-ms. Every command runs on a private state root
of its own that holds a copy of the registered state the bench's session was given once: a
command moves the state it acts on, and a second run on the moved state has no work to do.
A pair whose command did not do its work on either side is not timed and fails the run. A command
without a valid target would otherwise be measured as if it had done its work, and it can exit 0:
one run without a session of its own acts on the session the caller's environment names, finds no
state for it in the private root and answers "(none)". So each command names the bench's session,
and after a run the bench reads what the run left: the session must stand at the node the command
reaches, the recording-on run must have appended one row of that command at that node to the
session's spool stream, and the recording-off run must have appended none. R below 20 is
refused: with fewer pairs the nearest-rank p95 is the maximum, not a percentile.

Exit 0 when every bound holds, 1 when one is exceeded, 2 on a refused argument, when the bench's
session cannot be registered (no command then has a target) and when recording is off in the
environment the bench runs in: the recording-on side would then run with recording off as
well, and the run would pass on a difference that is not the recording's.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.telemetry import live, report  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
MIN_PAIRS = 20
OFF_ENV = "AGENTCTL_TELEMETRY"
CLOCK = "cpu"
EMIT_SNIPPET = ("import sys, time; sys.path.insert(0, %r); c = time.process_time(); t = time.perf_counter(); "
                "from lib.telemetry import live; "
                "e = live.emit_event('telemetry:bench', 'decision', 'telemetry:recorder', {'bench': True}); "
                "print((time.process_time() - c) * 1000, (time.perf_counter() - t) * 1000, e is not None)")
BENCH_SESSION = "telemetry-bench"
# The bench's session, registered once in a private state root: the state each command of the
# sequence needs to have a target. Every command names it: a command without --session acts on
# the session the caller's environment names, which holds no state in the bench's roots.
REGISTER = ("start", "--session", BENCH_SESSION, "--task", "telemetry-bench")
SEQUENCE = (("status", "--session", BENCH_SESSION),
            ("classify", "--session", BENCH_SESSION, "--title", "bench"))
REGISTERED_NODE = "CLASSIFIED"
# The node each command leaves the bench's session at, on a fresh copy of the registered state.
REACHED = {"status": REGISTERED_NODE, "classify": "ROUTED"}


def p95(values: list) -> float:
    """Nearest-rank 95th percentile."""
    ordered = sorted(values)
    return ordered[max(math.ceil(0.95 * len(ordered)), 1) - 1]


def _children_cpu_ms() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (usage.ru_utime + usage.ru_stime) * 1000


def _timed(command: list, env: dict) -> "tuple[float, float, int]":
    """(CPU ms, wall ms, exit code) of one child run: its user+system time, elapsed time and status."""
    cpu, started = _children_cpu_ms(), time.perf_counter()
    done = subprocess.run(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return _children_cpu_ms() - cpu, (time.perf_counter() - started) * 1000, done.returncode


def hook_run(env: dict) -> "tuple[float, float]":
    """(CPU ms, wall ms) of the emission in a fresh interpreter (the import of the emitter
    included, the interpreter's start-up not). A child that failed or whose emitter appended no
    line is not timed: it answers no time, whether it printed one before failing or none."""
    done = subprocess.run([sys.executable, "-c", EMIT_SNIPPET % str(SCRIPTS)], env=env, capture_output=True,
                         text=True, check=False)
    if done.returncode != 0:
        return math.inf, math.inf
    out = done.stdout.strip().splitlines()
    try:
        cpu, wall, appended = out[-1].split()
    except (IndexError, ValueError):
        return math.inf, math.inf
    if appended != "True":
        return math.inf, math.inf
    try:
        return float(cpu), float(wall)
    except ValueError:
        return math.inf, math.inf


def command_run(verb: tuple, env: dict, state_root: str) -> "tuple[float, float, int]":
    return _timed([sys.executable, str(SCRIPTS / "agentctl-cli.py"), "--state-root", state_root, *verb], env)


def pair_excess(verb: tuple, on: dict, off: dict) -> "tuple[float | None, str | None]":
    """(the pair's CPU-ms excess, a failure naming why the pair cannot be timed). A pair whose
    command did not do its work on either side is refused, never timed: its time would measure
    a failing CLI or a command without a target, not the recording overhead of the command's
    work. `on` and `off` are the two runs as `timed_run` reports them."""
    name, expected = " ".join(verb), REACHED[verb[0]]
    for side, run in (("recording-on", on), ("recording-off", off)):
        if run["cost"][2] != 0:
            return None, f"'{name}' exited {run['cost'][2]} on the {side} side: not timed"
        if run["node"] != expected:
            return None, (f"'{name}' left the bench's session at {run['node']!r}, not "
                          f"{expected!r}, on the {side} side: not timed")
    commands = [row for row in on["rows"] if row.get("kind") == "command"]
    recorded = [row for row in commands if _names(row, verb[0], expected)]
    if len(recorded) != 1 or len(commands) != len(recorded):
        return None, (f"'{name}' appended {len(recorded)} command row(s) of its own at {expected!r} "
                      f"and {len(commands) - len(recorded)} of another run with recording on, "
                      "where 1 and 0 are due: not timed")
    if off["rows"]:
        return None, f"'{name}' appended {len(off['rows'])} row(s) with recording off: not timed"
    return on["cost"][0] - off["cost"][0], None


def _names(row: dict, command: str, node: str) -> bool:
    """Whether a spool row is the `command` row of one successful run of `command` that left
    the bench's session at `node`."""
    fields = row.get("fields") or {}
    return (row.get("kind") == "command" and row.get("session_id") == BENCH_SESSION
            and fields.get("command") == command and fields.get("outcome") == "ok"
            and fields.get("node_after") == node)


def timed_run(verb: tuple, env: dict, registered: Path, base: Path) -> dict:
    """One command run on a fresh copy of the registered state, with what it left behind:
    its CPU and wall time with its exit code, the node the bench's session stands at afterwards
    and the rows it appended to the session's spool stream."""
    stream = live.spool_dir() / f"{BENCH_SESSION}.jsonl"
    try:
        offset = stream.stat().st_size
    except OSError:
        offset = 0
    root = fresh(registered, base)
    cost = command_run(verb, env, root)
    return {"cost": cost, "node": node_in(root), "rows": rows_from(stream, offset)}


def node_in(state_root: str) -> "str | None":
    """The node the bench's session stands at in one private state root, read from the state
    file itself; None when the file is missing or cannot be read."""
    try:
        with open(Path(state_root) / f"{BENCH_SESSION}.json", encoding="utf-8") as handle:
            return json.load(handle)["node"]
    except (OSError, ValueError, KeyError):
        return None


def rows_from(stream: Path, offset: int) -> list:
    """The rows a spool stream holds beyond its first `offset` bytes; none when the stream
    cannot be read or holds an unfinished line."""
    try:
        with open(stream, "rb") as handle:
            handle.seek(offset)
            return [json.loads(line) for line in handle.read().decode("utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return []


def registered_root(off: dict, base: Path) -> Path:
    """A private state root holding the bench's session in its registered state. The
    registration is the bench's own preparation and is never timed. Without it no command of
    the sequence has a target, which is a defect of the bench and not a cost of recording."""
    root = base / "registered"
    root.mkdir()
    command = " ".join(REGISTER)
    exit_code = command_run(REGISTER, off, str(root))[2]
    node = node_in(str(root))
    if exit_code != 0 or node != REGISTERED_NODE:
        raise ValueError(f"the bench's session could not be registered in a private state root "
                         f"({command} exited {exit_code} and left the session at {node!r}, not "
                         f"{REGISTERED_NODE!r}): no command then has a target")
    return root


def fresh(registered: Path, base: Path) -> str:
    """A new private state root holding a copy of the registered one, for one command run."""
    root = Path(tempfile.mkdtemp(dir=base))
    shutil.copytree(registered, root, dirs_exist_ok=True)
    return str(root)


def bench(hook_runs: int, pairs: int, hook_bound_ms: float, command_bound_ms: float,
          sequence: tuple = SEQUENCE) -> dict:
    if pairs < MIN_PAIRS:
        raise ValueError(f"--pairs {pairs} is below {MIN_PAIRS}")
    if not live.enabled():
        raise ValueError(f"recording is off in this environment ({OFF_ENV}=off): the recording-on side "
                         "would run with recording off as well, and nothing of the recording would be timed")
    env = dict(os.environ)
    off = {**env, OFF_ENV: "off"}
    hooks = [hook_run(env) for _ in range(hook_runs)]
    hook = p95([cpu for cpu, _ in hooks])
    hook_wall = p95([wall for _, wall in hooks])
    commands, commands_wall, refused = {}, {}, {}
    with tempfile.TemporaryDirectory(prefix="telemetry-bench-") as base:
        registered = registered_root(off, Path(base))
        for verb in sequence:
            runs = [(timed_run(verb, env, registered, Path(base)),
                     timed_run(verb, off, registered, Path(base))) for _ in range(pairs)]
            excesses, walls, failures = [], [], []
            for on, off_run in runs:
                excess, failure = pair_excess(verb, on, off_run)
                if failure:
                    failures.append(failure)
                    continue
                excesses.append(excess)
                walls.append(on["cost"][1] - off_run["cost"][1])
            name = " ".join(verb)
            refused[name] = failures
            if excesses:
                commands[name] = p95(excesses)
                commands_wall[name] = p95(walls)
    untimed = sum(1 for sample in hooks if not all(math.isfinite(value) for value in sample))
    failures = ([f"hook emission p95 {hook:.1f} ms > {hook_bound_ms} ms"] if hook > hook_bound_ms else [])
    failures += [f"{untimed} of the {hook_runs} hook emission(s) gave no time"] * (untimed > 0)
    failures += [f"{name} excess p95 {ms:.1f} ms > {command_bound_ms} ms"
                 for name, ms in commands.items() if ms > command_bound_ms]
    failures += [f"{name}: {reason}" for name, reasons in refused.items() for reason in reasons]
    return {"ok": not failures, "clock": CLOCK, "hook_p95_ms": hook, "hook_wall_p95_ms": hook_wall,
            "command_excess_p95_ms": commands, "command_excess_wall_p95_ms": commands_wall,
            "refused_pairs": {k: len(v) for k, v in refused.items()},
            "pairs": pairs, "hook_runs": hook_runs, "failures": failures}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hook-runs", type=int, default=1000)
    parser.add_argument("--pairs", type=int, default=MIN_PAIRS)
    parser.add_argument("--hook-bound-ms", type=float, default=20.0,
                        help="bound on the hook emission's CPU-time p95 (default 20)")
    parser.add_argument("--command-bound-ms", type=float, default=report.RECORDER_BOUND_MS,
                        help="bound on each command's CPU-time excess p95")
    args = parser.parse_args(argv)
    report.emit_usage("bench")
    try:
        result = bench(args.hook_runs, args.pairs, args.hook_bound_ms, args.command_bound_ms)
    except ValueError as error:
        print(f"telemetry-bench.py: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
