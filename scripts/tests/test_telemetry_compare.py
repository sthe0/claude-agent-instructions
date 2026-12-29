"""telemetry-compare.py, telemetry-synthetic-task.py and telemetry-bench.py: the record side
against the transcript side over one task set, the synthetic top-up, the trace classifier and the
recording-cost bounds."""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import uuid
from pathlib import Path
from unittest import mock

import pytest

from lib.telemetry import store
from telemetry_import_support import _gz_tar, _sha, at, bash_call, bash_result, put, world  # noqa: F401
from telemetry_live_support import start, tasks

SCRIPTS = Path(__file__).resolve().parents[1]
STEPS = ((10, "classify", "ROUTED"), (100, "plan", "PLANNING"), (400, "approve", "APPROVED"),
         (1000, "record-result", "VERIFYING"))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compare = _load("telemetry-compare")
driver = _load("telemetry-synthetic-task")
bench = _load("telemetry-bench")


# --- the record ------------------------------------------------------------------------------


def event(session, kind, seconds, fields, provenance) -> str:
    event_id = str(uuid.uuid4())
    put("events", {"event_id": event_id, "session_id": session, "kind": kind, "source_key": f"test:{kind}",
                   "provenance": provenance, "time": at(seconds), "fields": json.dumps(fields)})
    return event_id


def make_task(task_id, provenance="live", seconds=0, session=None, bind=True, synthetic=0, status="resolved"):
    """A task opened by an event in `session`; the epoch is that event's id, carried as task_epoch
    so an unbound shared session still attributes its rows."""
    session = session or f"s-{task_id}"
    put("sessions", {"session_id": session, "core_head": "h1", "started_at": at(seconds)})
    epoch = str(uuid.uuid4())
    put("events", {"event_id": epoch, "session_id": session, "kind": "task", "source_key": "test:task",
                   "provenance": provenance, "time": at(seconds),
                   "fields": json.dumps({"action": "open", "task_id": task_id, "task_epoch": epoch})})
    key = (store.origin_id(), task_id, epoch)
    put("tasks", {"origin": key[0], "task_id": task_id, "epoch": epoch, "opened_at": at(seconds),
                  "weight_class": "small", "synthetic": synthetic, "status": status})
    if bind:
        _bind(session, key)
    return key


def _bind(session, key, role=None):
    conn = store.open_record()
    conn.execute("INSERT OR IGNORE INTO sessions (session_id, core_head, started_at) VALUES (?, 'h1', ?)",
                 (session, at(0)))
    conn.execute("UPDATE sessions SET task_origin = ?, task_id = ?, task_epoch = ?, role = ? WHERE session_id = ?",
                 (*key, role, session))
    conn.commit()
    conn.close()


def steps(key, session, provenance="live", offset=0):
    for seconds, _, node in STEPS:
        event(session, "command", offset + seconds, {"node_after": node, "task_epoch": key[2]}, provenance)


def transcript_lines(offset=0, delay=1):
    lines = []
    for seconds, verb, _ in STEPS:
        call = f"c{offset + seconds}"
        lines += [bash_call(offset + seconds, call, f"python3 ~/claude-agent-instructions/scripts/agentctl-cli.py {verb}"),
                  bash_result(offset + seconds + delay, call)]
    return lines


def loss(session):
    put("losses", {"session_id": session, "loss_mode": compare.PARTIAL_LOSS, "count": 1})


def live_task(world, task_id, transcript=True, **kwargs):
    key = make_task(task_id, **kwargs)
    steps(key, f"s-{task_id}")
    if transcript:
        world.transcript(f"s-{task_id}", transcript_lines())
    return key


def chosen_live(conn=None):
    conn = conn or store.open_readonly()
    return compare.live_set(conn, compare.local_transcripts(), compare._live_paths(conn))


# --- the historical side ---------------------------------------------------------------------

def historical_task(task_id, session=None, bind=True, offset=0):
    session = session or f"s-{task_id}"
    key = make_task(task_id, "imported", offset, session, bind)
    steps(key, session, "imported", offset)
    return key


def snapshot(world, members: dict, wrong_sha=False):
    """(premises, snapshot path): the snapshot holds `members` (session -> transcript lines)."""
    path = world.tmp / "snapshot.tar.gz"
    _gz_tar(path, [(f"p/{s}.jsonl", b"".join(json.dumps(o).encode() + b"\n" for o in lines))
                   for s, lines in members.items()])
    premises = {"transcript_snapshot_sha256": "0" * 64 if wrong_sha else _sha(path), "analysis_cutoff": at(10_000)}
    return premises, path


def run_historical(world, members, min_tasks=1, wrong_sha=False):
    premises, path = snapshot(world, members, wrong_sha)
    conn = store.open_readonly()
    try:
        return compare.historical(conn, premises, path, min_tasks)
    finally:
        conn.close()


def shares_agree(payload):
    return all(abs(p["record"] - p["transcript"]) < 1e-9 for p in payload["phases"].values())


# --- tolerance and agreement -----------------------------------------------------------------

def test_tolerance_is_max_of_two_points_and_reconstruction_half_width():
    assert compare.tolerance({"lo": 0.10, "hi": 0.20, "se": 0.5}) == pytest.approx(0.05)
    assert compare.tolerance({"lo": 0.10, "hi": 0.11, "se": 0.5}) == pytest.approx(0.02)


def test_compare_fails_above_tolerance():
    same = compare.agreement([{"order": 100}], [{"order": 100}], [{"order": 100}])
    assert same["ok"]
    apart = compare.agreement([{"order": 100}], [{"order": 50, "planning": 50}], [{"order": 50, "planning": 50}])
    assert not apart["ok"]
    assert apart["phases"]["order"]["difference"] == pytest.approx(0.5)
    near = compare.agreement([{"order": 100}], [{"order": 99, "planning": 1}], [{"order": 99, "planning": 1}])
    assert near["ok"]


def _weighted(record, call, result):
    """One task of 100 s beside four of 5 s, planning on the long task alone."""
    short = {"execution": 5_000}
    return compare.agreement([record] + [dict(short)] * 4, [call] + [dict(short)] * 4,
                             [result] + [dict(short)] * 4)


def test_shares_are_weighed_by_time_and_come_with_the_exact_ms_they_are_made_of():
    result = _weighted({"planning": 60_000, "execution": 40_000}, {"planning": 54_000, "execution": 46_000},
                       {"planning": 66_000, "execution": 34_000})
    assert result["ok"], result
    planning = result["phases"]["planning"]
    assert (planning["record_ms"], planning["transcript_ms"]) == ([60_000, 120_000], [54_000, 120_000])
    assert (planning["record"], planning["transcript"], planning["lo"], planning["hi"]) == pytest.approx((0.5, 0.45, 0.45, 0.55))
    assert (planning["difference"], planning["difference_at_result"]) == pytest.approx((0.05, 0.05))
    assert planning["tolerance"] == pytest.approx(0.05) and planning["ok"]
    # the per-task shares, 54% of the long task's own time and four of 0, give the SE; it is
    # reported and adds nothing to the tolerance
    assert planning["se"] == pytest.approx(0.108)
    assert compare.side_shares([{"planning": 60_000, "execution": 40_000}] + [{"execution": 5_000}] * 4)["planning"]["se"] == \
        pytest.approx(0.12)


def test_a_difference_past_the_tolerance_fails_and_one_exactly_on_it_passes():
    call, result = {"planning": 60_000, "execution": 46_000}, {"planning": 72_000, "execution": 34_000}
    within = _weighted({"planning": 66_000, "execution": 40_000}, call, result)
    assert within["phases"]["planning"]["record_ms"] == [66_000, 126_000]
    assert within["phases"]["planning"]["tolerance"] == pytest.approx(6000 / 126_000)
    assert within["phases"]["planning"]["difference"] == pytest.approx(6000 / 126_000)
    assert within["ok"]
    # a millisecond moved from one phase to the other leaves both a millisecond past the tolerance
    beyond = _weighted({"planning": 66_001, "execution": 39_999}, call, result)
    assert not beyond["ok"]
    assert [phase for phase, stat in beyond["phases"].items() if not stat["ok"]] == ["execution", "planning"]
    assert compare.verdict(beyond) == compare.EXIT_DIFFER


def test_no_classified_time_is_missing_evidence_not_a_difference():
    empty = compare.agreement([], [], [])
    assert empty == {"ok": False, "error": compare.NO_TIME, "phases": {}}
    assert compare.verdict(empty) == compare.EXIT_PREMISE
    assert compare.verdict({"ok": True, "phases": {}}) == compare.EXIT_OK


# --- the common time mask ---------------------------------------------------------------------

VERB = {"ROUTED": "classify", "PLANNING": "plan", "APPROVED": "approve", "VERIFYING": "record-result"}
AGENTCTL = "python3 ~/claude-agent-instructions/scripts/agentctl-cli.py {}"
BASE_MS = compare.time_profile.epoch_or_iso_ms(at(0))
OVERLAP = [("a", [(0, "ROUTED"), (0.100, "PLANNING")], 0), ("b", [(0.080, "APPROVED"), (0.140, "VERIFYING")], 0)]


def _call(seconds, call_id, verb):
    return bash_call(seconds, call_id, AGENTCTL.format(verb))


def shared_session(world, session, tasks, provenance="live"):
    """`tasks`: [(task_id, [(seconds, node), …], synthetic)], epochs whose acts all lie in
    `session`, each row naming its own epoch and none bound to the session. An act is a
    recorded command event and a transcript call of the verb that leaves its node, its result
    at the same time. Returns ({task_id: key}, transcript lines); a live session's transcript
    is written out."""
    lines, keys = [], {}
    for task_id, acts, synthetic in tasks:
        keys[task_id] = make_task(task_id, provenance, acts[0][0], session, bind=False, synthetic=synthetic)
        for n, (seconds, node) in enumerate(acts):
            event(session, "command", seconds, {"node_after": node, "task_epoch": keys[task_id][2]}, provenance)
            lines += [_call(seconds, f"{task_id}-{n}", VERB[node]), bash_result(seconds, f"{task_id}-{n}")]
    lines = sorted(lines, key=lambda o: o["timestamp"])
    if provenance == "live":
        world.transcript(session, lines)
    return keys, lines


def masked_live(keys):
    """(counts, {task_id: (record, call-time, result-time) ms}, removed spans) of the live side."""
    conn = store.open_readonly()
    paths = compare._live_paths(conn)
    chosen, counts = compare.live_set(conn, compare.local_transcripts(), paths)
    record, early, late, removed = compare.sides(chosen, paths, compare.session_windows(compare.epoch_windows(conn)))
    by_key = {key: (rec, use, result) for (key, _), rec, use, result in zip(chosen, record, early, late)}
    return counts, {task: by_key[key] for task, key in keys.items() if key in by_key}, removed


def _ms(paths):
    return [sum(part.values()) for part in paths]


def test_time_another_epoch_of_the_session_covers_is_dropped_once_on_every_path(world):
    """Task a holds [0, 100) ms of the session and b [80, 140): each keeps its own part alone."""
    keys, _ = shared_session(world, "s-overlap", OVERLAP)
    counts, sides, removed = masked_live(keys)
    assert counts["live_tasks_without_common_time"] == 0
    assert {task: _ms(paths) for task, paths in sides.items()} == {"a": [80] * 3, "b": [40] * 3}
    assert [(s["task"][1], s["reason"], s["start"] - BASE_MS, s["end"] - BASE_MS) for s in removed] == [
        ("a", "epoch_overlap", 80, 100), ("b", "epoch_overlap", 80, 100)]
    assert compare.excluded_ms(removed) == {"epoch_overlap": 40}


def test_the_window_of_an_epoch_left_out_of_the_set_still_takes_its_time(world):
    keys, _ = shared_session(world, "s-excluded", [("a", OVERLAP[0][1], 0), ("b", OVERLAP[1][1], 1)])
    counts, sides, removed = masked_live(keys)
    assert counts["live_tasks_synthetic"] == 1
    assert _ms(sides["a"]) == [80] * 3
    assert compare.excluded_ms(removed) == {"epoch_overlap": 20}


def test_historical_side_drops_the_same_time_from_the_same_windows(world):
    _, lines = shared_session(world, "s-overlap", OVERLAP, provenance="imported")
    status, payload = run_historical(world, {"s-overlap": lines})
    assert status == 0, payload
    assert payload["tasks"] == 2
    assert payload["excluded_ms"] == {"epoch_overlap": 40}
    assert {phase: (p["record_ms"], p["transcript_ms"]) for phase, p in payload["phases"].items()} == {
        "order": ([80, 120], [80, 120]), "planning": ([40, 120], [40, 120])}


def test_touching_and_concurrent_windows_keep_their_time_and_a_covered_epoch_keeps_none(world):
    keys, _ = shared_session(world, "s-touch", [
        ("a", [(0, "ROUTED"), (0.100, "PLANNING")], 0), ("b", [(0.100, "APPROVED"), (0.120, "VERIFYING")], 0),
        ("outer", [(0.200, "ROUTED"), (0.300, "PLANNING")], 0), ("inner", [(0.240, "APPROVED"), (0.260, "VERIFYING")], 0),
        ("first", [(0.400, "ROUTED"), (0.500, "PLANNING")], 0), ("second", [(0.480, "APPROVED"), (0.540, "VERIFYING")], 0),
        ("third", [(0.490, "APPROVED"), (0.510, "VERIFYING")], 0)])
    keys.update(shared_session(world, "s-parallel", [("alone", [(0, "ROUTED"), (0.100, "PLANNING")], 0)])[0])
    counts, sides, removed = masked_live(keys)
    assert counts["live_tasks_without_common_time"] == 2
    assert {task: _ms(paths) for task, paths in sides.items()} == {
        "a": [100] * 3, "b": [20] * 3, "outer": [80] * 3, "first": [80] * 3, "second": [30] * 3, "alone": [100] * 3}
    assert not [s for s in removed if s["task"][1] in ("a", "b", "alone")]


def test_time_before_one_path_s_first_point_is_dropped_from_all_three(world):
    key = make_task("a", "live", 0, "s-late", bind=False)
    for seconds, node in ((0, "ROUTED"), (0.100, "PLANNING")):
        event("s-late", "command", seconds, {"node_after": node, "task_epoch": key[2]}, "live")
    world.transcript("s-late", [_call(0.030, "c1", "classify"), bash_result(0.030, "c1")])
    counts, sides, removed = masked_live({"a": key})
    assert _ms(sides["a"]) == [70] * 3
    # only the call path lacks the time; a path that lacks none is not named
    assert compare.excluded_ms(removed) == {"uncovered": {"call": 30}}


def test_a_point_without_a_time_makes_the_time_around_it_unknown_on_every_path(world):
    key = make_task("a", "live", 0, "s-untimed", bind=False)
    acts = ((0, "ROUTED"), (0.100, "PLANNING"), (0.200, "APPROVED"), (0.300, "VERIFYING"))
    lines = []
    for n, (seconds, node) in enumerate(acts):
        event("s-untimed", "command", seconds, {"node_after": node, "task_epoch": key[2]}, "live")
        call = _call(seconds, f"c{n}", VERB[node])
        lines += [dict(call, timestamp=None) if n == 1 else call, bash_result(seconds, f"c{n}")]
    world.transcript("s-untimed", lines)
    counts, sides, removed = masked_live({"a": key})
    assert _ms(sides["a"]) == [100] * 3
    assert compare.excluded_ms(removed) == {"ambiguous": {"call": 200}}


def test_a_timed_node_no_table_names_counts_as_other_on_the_record_and_the_transcript(world):
    key = make_task("a", "live", 0, "s-other", bind=False)
    acts = ((0, "PLANNING"), (0.100, "SOME_LATER_NODE"), (0.200, "PLANNING"), (0.300, "VERIFYING"))
    lines = []
    verbs = ("plan", "status", "plan", "record-result")
    for n, ((seconds, node), verb) in enumerate(zip(acts, verbs)):
        event("s-other", "command", seconds, {"node_after": node, "task_epoch": key[2]}, "live")
        lines += [_call(seconds, f"c{n}", verb), bash_result(seconds, f"c{n}")]
    world.transcript("s-other", lines)
    _, sides, _ = masked_live({"a": key})
    result = compare.agreement(*[[part] for part in sides["a"]])
    assert result["ok"], result
    assert [result["phases"]["other"][field] for field in ("record_ms", "transcript_ms")] == [[100, 300]] * 2


def test_an_epoch_left_without_common_time_is_counted_before_the_tasks_are(world):
    keys, lines = shared_session(world, "s-contained", [
        ("outer", [(0, "ROUTED"), (0.100, "PLANNING")], 0), ("inner", [(0.040, "APPROVED"), (0.060, "VERIFYING")], 0)])
    chosen, counts = chosen_live()
    assert [k for k, _ in chosen] == [keys["outer"]]
    assert counts["live_tasks_without_common_time"] == 1
    status, payload = compare.live(2, False, 0)
    assert status == compare.EXIT_PREMISE
    assert (payload["tasks"], payload["live_tasks_without_common_time"], payload["ok"]) == (1, 1, False)
    assert "phases" not in payload
    _, lines = shared_session(world, "s-imported", [("outer", [(2, "ROUTED"), (2.100, "PLANNING")], 0),
                                                    ("inner", [(2.040, "APPROVED"), (2.060, "VERIFYING")], 0)],
                              provenance="imported")
    status, payload = run_historical(world, {"s-imported": lines}, min_tasks=2)
    assert status == compare.EXIT_PREMISE
    assert (payload["tasks"], payload["historical_tasks_without_common_time"], payload["ok"]) == (1, 1, False)
    status, payload = run_historical(world, {"s-imported": lines})
    assert status == 0, payload
    # 40 ms before the inner epoch's window and 40 after it, the latter still in the phase the
    # inner epoch's last act named
    assert {phase: p["record_ms"] for phase, p in payload["phases"].items()} == {
        "order": [40, 80], "verification": [40, 80]}


def test_a_transcript_line_no_reader_parses_leaves_its_task_out_under_its_own_count(world):
    kept = live_task(world, "t1")
    live_task(world, "t2", transcript=False)
    path = world.transcript("s-t2", transcript_lines())
    with open(path, "ab") as handle:
        handle.write(b"not a json line\n\n")
    assert compare.file_calls(path) == (compare.transcript_calls(transcript_lines()), 1)
    chosen, counts = chosen_live()
    assert [k for k, _ in chosen] == [kept]
    assert counts["live_tasks_transcript_corrupt"] == 1


def test_historical_task_whose_snapshot_member_holds_an_unreadable_line_is_left_out(world):
    historical_task("t1")
    historical_task("t2", offset=2000)
    path = world.tmp / "corrupt.tar.gz"
    _gz_tar(path, [("p/s-t1.jsonl", _jsonl(transcript_lines())),
                   ("p/s-t2.jsonl", _jsonl(transcript_lines(2000)) + b"not a json line\n")])
    premises = {"transcript_snapshot_sha256": _sha(path), "analysis_cutoff": at(10_000)}
    conn = store.open_readonly()
    try:
        status, payload = compare.historical(conn, premises, path, 1)
    finally:
        conn.close()
    assert status == 0, payload
    assert (payload["tasks"], payload["historical_tasks_transcript_corrupt"]) == (1, 1)


def test_a_transcript_that_cannot_be_read_is_missing_evidence_not_a_left_out_task(world):
    live_task(world, "t1", transcript=False)
    (world.projects / "p" / "s-t1.jsonl").mkdir(parents=True)
    status, payload = compare.live(1, False, 0)
    assert status == compare.EXIT_PREMISE
    assert "cannot be read" in payload["error"]


def test_a_call_that_never_got_its_result_leaves_its_time_unknown_at_result_time(world):
    key = make_task("a", "live", 0, "s-unfinished", bind=False)
    for seconds, node in ((0, "ROUTED"), (0.100, "PLANNING"), (0.200, "VERIFYING")):
        event("s-unfinished", "command", seconds, {"node_after": node, "task_epoch": key[2]}, "live")
    world.transcript("s-unfinished", [_call(0, "c0", "classify"), bash_result(0, "c0"), _call(0.100, "c1", "plan"),
                                      _call(0.200, "c2", "record-result"), bash_result(0.200, "c2")])
    counts, sides, removed = masked_live({"a": key})
    # before the call that got no result every path places the time; from its call on the result
    # path cannot say when the session left the node, to the end of the window
    assert counts["live_tasks_without_common_time"] == 0
    assert list(sides["a"]) == [{"order": 100}] * 3
    assert _ms(sides["a"]) == [100] * 3
    assert compare.excluded_ms(removed) == {"ambiguous": {"result": 100}}


def test_landing_time_is_the_union_of_its_intervals_and_only_in_the_time_that_remains():
    points, landing = [(0, "PLANNING"), (1000, "APPROVED")], [
        {"task": "t", "branch": "b", "start": 200, "end": 500}, {"task": "t", "branch": "b", "start": 400, "end": 700}]
    assert compare.phase_ms(points, landing, (0, 1000)) == {"planning": 500, "landing": 500}
    assert compare.masked_phase_ms([(0, 300), (600, 800)], points, landing) == {"planning": 300, "landing": 200}


def test_a_landing_call_bounds_its_interval_on_both_transcript_paths():
    """A transcript's landing calls reach the interval finder with the times the transcript
    wrote, as the transcript reader hands them out: the finder converts a time itself and reads
    none that already came as milliseconds, which leaves a session without landing time."""
    land = "python3 scripts/land-branch.py --task t"
    calls = compare.transcript_calls([
        _call(0, "c0", "classify"), bash_result(0, "c0"), _call(5, "c1", "approve"), bash_result(5, "c1"),
        bash_call(10, "c2", land), bash_result(12, "c2", "Exit code 1"),
        bash_call(40, "c3", land), bash_result(42, "c3"), _call(100, "c4", "execute"), bash_result(100, "c4")])
    ms = compare.time_profile.epoch_or_iso_ms
    for at_result, bounds in ((False, (10, 40)), (True, (12, 42))):
        points, landing = compare.call_path(calls, at_result)
        assert [(i["start"], i["end"]) for i in landing] == [(ms(at(bounds[0])), ms(at(bounds[1])))]
        # the interval is counted once, out of the phase it covers
        phases = compare.phase_ms(points, landing, (ms(at(0)), ms(at(100))))
        assert phases == {"order": 5000, "landing": 30000, "execution": 65000}


def test_results_at_one_time_keep_the_order_of_their_calls():
    """Two commands answered at one time leave the session in the node of the later call on
    either timing: at result time the node names must not decide which came last."""
    lines = [_call(0, "c0", "classify"), bash_result(0, "c0"),
             _call(10, "c1", "record-result"), _call(10, "c2", "execute"),
             bash_result(10, "c1"), bash_result(10, "c2"), _call(50, "c3", "resolve"), bash_result(50, "c3")]
    window = tuple(compare.time_profile.epoch_or_iso_ms(at(seconds)) for seconds in (0, 60))
    for at_result in (False, True):
        points, _ = compare.call_path(compare.transcript_calls(lines), at_result)
        assert compare.phase_ms(points, [], window) == {"order": 10000, "execution": 40000, "resolution": 10000}


def test_tied_points_add_no_time_and_reversed_windows_hold_none():
    tied = [(0, "PLANNING"), (100, "APPROVED"), (100, "DIAGNOSING")]
    assert compare.phase_ms(tied, [], (0, 200)) == {"planning": 100, "difficulty": 100}
    full = {"record": [(0, "PLANNING"), (1000, "PLANNING")]}
    kept, removed = compare.common_mask((100, 50), [], full)
    assert kept == [] and not any(removed.values())
    assert compare.common_mask((0, 1000), [(900, 100)], full)[0] == [(0, 1000)]
    # the time around a point without one is taken out of what remains alone, whole where it
    # lies inside and cut at the edges
    assert compare._inside([(0, 100), (200, 300)], [(50, 250)]) == [(50, 100), (200, 250)]
    assert compare._inside([(0, 100)], []) == []


# --- the historical side ---------------------------------------------------------------------

def test_historical_transcript_side_computed_over_the_record_side_task_set(world):
    historical_task("t1")
    historical_task("t2", offset=2000)
    historical_task("t3", offset=4000)
    status, payload = run_historical(world, {"s-t1": transcript_lines(), "s-t2": transcript_lines(2000)})
    assert status == 0, payload
    assert payload["tasks"] == 2
    assert payload["historical_tasks_without_transcript"] == 1
    assert set(payload["phases"]) == {"order", "planning", "execution"}
    assert shares_agree(payload)


def _filler(seconds, index):
    """A non-Bash transcript line of about one kilobyte."""
    return {"type": "assistant", "timestamp": at(seconds), "uuid": f"f{index}",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "x" * 1000}]}}


def _jsonl(lines) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in lines)


def test_historical_snapshot_reading_peak_memory_is_bounded_by_calls_not_lines(world):
    import tracemalloc
    members, wanted = [], set()
    for n in range(3):
        session, offset = f"s-m{n}", 2000 * n
        calls = transcript_lines(offset)
        filler = [_filler(offset + 0.5, i) for i in range(16_000)]
        lines = calls[:2] + filler[:8000] + calls[2:4] + filler[8000:] + calls[4:]
        members.append((f"p/{session}.jsonl", _jsonl(lines)))
        wanted.add(session)
    path = world.tmp / "big.tar.gz"
    _gz_tar(path, members)
    expected = {name[2:-6]: (compare.transcript_calls(json.loads(row) for row in data.splitlines()), 0)
                for name, data in members}
    del members
    tracemalloc.start()
    try:
        got = compare.snapshot_calls(path, wanted)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024, peak
    assert got == expected
    assert all(len(calls) == len(transcript_lines()) // 2 for calls, _ in got.values())


def test_historical_snapshot_pairs_a_call_split_across_two_members_of_one_session(world):
    lines = transcript_lines()
    first, second = lines[:3], lines[3:]
    path = world.tmp / "split.tar.gz"
    _gz_tar(path, [("p/a/s-t1.jsonl", _jsonl(first)), ("p/b/s-t1.jsonl", _jsonl(second))])
    got = compare.snapshot_calls(path, {"s-t1"})
    assert got == {"s-t1": (compare.transcript_calls(lines), 0)}
    assert len(got["s-t1"][0]) == len(lines) // 2


def test_compare_refuses_a_snapshot_with_another_sha256(world):
    historical_task("t1")
    status, payload = run_historical(world, {"s-t1": transcript_lines()}, wrong_sha=True)
    assert status == compare.EXIT_PREMISE
    assert "sha256" in payload["error"]


def test_historical_task_missing_from_the_snapshot_left_out_of_both_sides(world):
    historical_task("t1")
    historical_task("t2", offset=2000)
    status, payload = run_historical(world, {"s-t1": transcript_lines()})
    assert status == 0, payload
    assert payload["tasks"] == 1
    assert payload["historical_tasks_without_transcript"] == 1


def test_historical_side_fails_when_no_task_joins_the_snapshot(world):
    historical_task("t1")
    status, payload = run_historical(world, {"s-other": transcript_lines()})
    assert status == compare.EXIT_PREMISE
    assert payload["tasks"] == 0
    assert payload["ok"] is False
    assert "fewer than 1" in payload["error"]
    assert "phases" not in payload


def test_historical_transcript_side_splits_a_session_at_task_boundaries(world):
    historical_task("t1", session="shared", bind=False)
    historical_task("t2", session="shared", bind=False, offset=2000)
    status, payload = run_historical(world, {"shared": transcript_lines() + transcript_lines(2000)})
    assert status == 0, payload
    assert payload["tasks"] == 2
    assert shares_agree(payload)
    # t2's window opens 10 s inside the verification t1 left open, and the second before t1's
    # first result lies on no result-time path: 600 + 600 of 989 + 1000.
    assert payload["phases"]["execution"]["record"] == pytest.approx(1200 / 1989)


def test_historical_task_with_partially_recorded_session_left_out_of_both_sides(world):
    historical_task("t1")
    historical_task("t2", offset=2000)
    loss("s-t2")
    status, payload = run_historical(world, {"s-t1": transcript_lines(), "s-t2": transcript_lines(2000)})
    assert status == 0, payload
    assert payload["tasks"] == 1
    assert payload["historical_tasks_partially_recorded"] == 1


def test_historical_task_with_unimported_transcript_left_out_of_both_sides(world):
    historical_task("t1")
    key = historical_task("t2", offset=2000)
    _bind("s-t2-child", key)
    members = {"s-t1": transcript_lines(), "s-t2": transcript_lines(2000), "s-t2-child": transcript_lines(2000)}
    status, payload = run_historical(world, members)
    assert status == 0, payload
    assert payload["tasks"] == 1
    assert payload["historical_tasks_transcript_not_imported"] == 1


def test_historical_task_whose_session_two_sources_place_left_out_of_both_sides(world):
    historical_task("t1")
    key = historical_task("t2", offset=2000)
    event("s-t2", "command", 2050, {"node_after": "EXECUTING", "task_epoch": key[2]}, "live")
    status, payload = run_historical(world, {"s-t1": transcript_lines(), "s-t2": transcript_lines(2000)})
    assert status == 0, payload
    assert payload["tasks"] == 1
    assert payload["historical_tasks_mixed_source"] == 1


def test_historical_task_whose_session_holds_a_row_of_an_unnamed_source_left_out(world):
    historical_task("t1")
    key = historical_task("t2", offset=2000)
    event("s-t2", "command", 2050, {"node_after": "EXECUTING", "task_epoch": key[2]}, "fixture:unresolved")
    status, payload = run_historical(world, {"s-t1": transcript_lines(), "s-t2": transcript_lines(2000)})
    assert status == 0, payload
    assert payload["tasks"] == 1
    assert payload["historical_tasks_unresolved_provenance"] == 1


def test_historical_task_with_unreplayed_input_left_out_of_both_sides(world, monkeypatch):
    historical_task("t1")
    historical_task("t2", offset=2000)
    monkeypatch.setattr(store, "spool_state", lambda stem: (4096, "fixture:new-generation") if stem == "s-t2" else None)
    status, payload = run_historical(world, {"s-t1": transcript_lines(), "s-t2": transcript_lines(2000)})
    assert status == 0, payload
    assert payload["tasks"] == 1
    assert payload["historical_tasks_spool_uncommitted"] == 1


def test_historical_task_with_transcriptless_judge_contour_stays_in_both_sides(world):
    key = historical_task("t1")
    _bind("s-t1-judge", key, role=compare.JUDGE_ROLE)
    event("s-t1-judge", "judge", 50, {"task_epoch": key[2]}, "imported")
    status, payload = run_historical(world, {"s-t1": transcript_lines()})
    assert status == 0, payload
    assert payload["tasks"] == 1
    assert payload["historical_tasks_without_transcript"] == 0
    assert shares_agree(payload)


# --- the live side ---------------------------------------------------------------------------

def test_live_side_excludes_partially_recorded_and_open_tasks(world):
    kept = live_task(world, "t1")
    live_task(world, "t2", seconds=0)
    loss("s-t2")
    live_task(world, "t3", status="open")
    chosen, counts = chosen_live()
    assert [k for k, _ in chosen] == [kept]
    assert counts["live_tasks_partially_recorded"] == 1
    assert counts["live_tasks_open"] == 1


def test_live_side_excludes_imported_only_tasks(world):
    kept = live_task(world, "t1")
    historical_task("t2")
    world.transcript("s-t2", transcript_lines())
    chosen, counts = chosen_live()
    assert [k for k, _ in chosen] == [kept]
    assert counts["live_tasks_imported_only"] == 1


def test_live_side_excludes_tasks_with_an_imported_session(world):
    kept = live_task(world, "t1")
    key = live_task(world, "t2")
    _bind("s-t2-child", key)
    event("s-t2-child", "command", 200, {"node_after": "PLANNING", "task_epoch": key[2]}, "imported")
    world.transcript("s-t2-child", transcript_lines())
    chosen, counts = chosen_live()
    assert [k for k, _ in chosen] == [kept]
    assert counts["live_tasks_mixed_provenance"] == 1


def test_live_task_with_unreplayed_input_left_out_of_both_sides(world, monkeypatch):
    kept = live_task(world, "t1")
    live_task(world, "t2")
    monkeypatch.setattr(store, "spool_state", lambda stem: (4096, "fixture:new-generation") if stem == "s-t2" else None)
    chosen, counts = chosen_live()
    assert [k for k, _ in chosen] == [kept]
    assert counts["live_tasks_spool_uncommitted"] == 1


def test_live_task_without_transcript_left_out_of_both_sides(world):
    kept = live_task(world, "t1")
    live_task(world, "t2", transcript=False)
    conn = store.open_readonly()
    chosen, counts = chosen_live(conn)
    assert [k for k, _ in chosen] == [kept]
    assert counts["live_tasks_without_transcript"] == 1
    paths = compare._live_paths(conn)
    record, early, late, _ = compare.sides(chosen, paths, compare.session_windows(compare.epoch_windows(conn)))
    assert len(record) == len(early) == len(late) == 1
    assert compare.agreement(record, early, late)["ok"]


def test_task_with_transcriptless_judge_contour_stays_in_the_live_set(world):
    key = live_task(world, "t1")
    event("s-t1", "spawn_cost", 20, {"task_epoch": key[2]}, "imported")
    _bind("s-t1-judge", key, role=compare.JUDGE_ROLE)
    event("s-t1-judge", "judge", 50, {"task_epoch": key[2]}, "imported")
    chosen, counts = chosen_live()
    assert [k for k, _ in chosen] == [key]
    assert counts["live_tasks_without_transcript"] == counts["live_tasks_mixed_provenance"] == 0


def test_synthesize_tops_up_to_min_tasks(world, monkeypatch):
    live_task(world, "t1")
    made = []

    class FakeDriver:
        @staticmethod
        def run(count, trace=False):
            for _ in range(count):
                made.append(live_task(world, f"syn{len(made)}", synthetic=1, seconds=10 * len(made)))
            return []

    monkeypatch.setattr(compare, "load_driver", lambda: FakeDriver)
    status, payload = compare.live(3, True, 10)
    assert status == 0, payload
    assert (payload["tasks"], payload["synthesized"]) == (3, 2)
    status, payload = compare.live(6, True, 1)
    assert status == compare.EXIT_PREMISE
    assert payload["synthesized"] == 1
    assert payload["live_tasks_synthetic"] == 2
    assert len(made) == 3


def test_driver_run_task_reads_synthetic_true(world, monkeypatch):
    state_root = world.tmp / "driver-state"

    def fake_run_task(prompt, env, trace_log=None):
        with mock.patch.dict(os.environ, env):
            start(state_root, "s-driver", "synthetic-task")
        return 0

    monkeypatch.setattr(driver, "run_task", fake_run_task)
    results = driver.run(1)
    assert results == [{"returncode": 0, "trace": None}]
    rows = [t for t in tasks() if t["task_id"] == "synthetic-task"]
    assert [t["synthetic"] for t in rows] == [1]


ENGINE_STEPS = ("reset", "submit-plan", "dispatch", "record-result", "verify-final")


def test_driver_prompt_walks_the_engine_against_an_isolated_state_root(world, monkeypatch):
    """The child is told to walk reset → submit-plan → dispatch → record-result → verify-final, each
    against the task's own --state-root; run as written, the walk reaches RESOLUTION."""
    handed = []

    def fake_run_task(prompt, env, trace_log=None):
        lines = [line.split("`")[1] for line in prompt.splitlines() if line.count("`") == 2]
        directives = []
        for line in lines:
            done = subprocess.run(["bash", "-c", line], env={**env, "CLAUDE_CODE_SESSION_ID": "s-walk"},
                                  capture_output=True, text=True, check=False)
            directives.append(json.loads(done.stdout))
        handed.append((lines, directives))
        return 0

    monkeypatch.setattr(driver, "run_task", fake_run_task)
    driver.run(2)
    roots = []
    for lines, directives in handed:
        argvs = [shlex.split(line) for line in lines]
        verbs = [argv[argv.index("--state-root") + 2] for argv in argvs if "--state-root" in argv]
        assert [verb for verb in verbs if verb in ENGINE_STEPS] == list(ENGINE_STEPS)
        task_roots = {argv[argv.index("--state-root") + 1] for argv in argvs}
        assert len(task_roots) == 1
        roots.append(task_roots.pop())
        assert all(d["ok"] for d in directives), directives
        assert directives[-1]["node"] == "RESOLUTION"
    assert len(set(roots)) == 2 and not any(Path(root).exists() for root in roots)


# --- trace ----------------------------------------------------------------------------------

def test_trace_classifies_hook_and_command_path_processes(tmp_path):
    log = tmp_path / "trace.log"
    log.write_text(
        '100 execve("/usr/bin/python3", ["python3", "/x/scripts/hook-guard-canon-readonly.py"], 0x7ffd /* 3 vars */) = 0\n'
        '100 openat(AT_FDCWD, "/etc/ld.so.cache", O_RDONLY|O_CLOEXEC) = 3\n'
        '101 execve("/usr/bin/python3", ["python3", "/x/scripts/agentctl-cli.py", "status"], 0x7ffd /* 3 vars */) = 0\n'
        "102 execve '/usr/bin/git' ['git', 'status']\n", encoding="utf-8")
    assert driver.classify_process(["python3", "/x/scripts/hook-prompt-reminders.py"]) == driver.HOOK_PATH
    assert driver.classify_process(["python3", "/x/scripts/agentctl-cli.py"]) == driver.COMMAND_PATH
    assert driver.trace_summary(log) == {driver.HOOK_PATH: 1, driver.COMMAND_PATH: 2}


# --- bench ----------------------------------------------------------------------------------

def _fake_runs(monkeypatch, hook_ms, excess):
    """hook_run costs hook_ms; each recording-on command run costs the next value of `excess`
    over its recording-off pair (CPU and wall-clock time alike), every run exiting 0. Each run
    is reported as one that did its work: the bench's session stands where its command leaves
    it, and a recording-on run appended its own row. The bench's registration of its session,
    a process of its own, is not started."""
    values = iter(excess)

    def timed_run(verb, env, registered, base):
        on = env.get(bench.OFF_ENV) != "off"
        reached = bench.REACHED[verb[0]]
        row = {"kind": "command", "session_id": bench.BENCH_SESSION,
               "fields": {"command": verb[0], "outcome": "ok", "node_after": reached}}
        return {"cost": (lambda v: (v, v, 0))(next(values)) if on else (0.0, 0.0, 0),
                "node": reached, "rows": [row] if on else []}

    monkeypatch.delenv(bench.OFF_ENV, raising=False)
    monkeypatch.setattr(bench, "hook_run", lambda env: (hook_ms, hook_ms))
    monkeypatch.setattr(bench, "registered_root", lambda off, base: base / "registered")
    monkeypatch.setattr(bench, "timed_run", timed_run)


def test_both_sides_in_one_call_report_each_and_exit_with_the_worse(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(compare, "_historical_side", lambda args: (compare.EXIT_OK, {"ok": True, "tasks": 5}))
    monkeypatch.setattr(compare, "live", lambda *a: (compare.EXIT_DIFFER, {"ok": False, "tasks": 3}))
    argv = ["--historical", "--live", "--premises", str(tmp_path / "p.json"),
            "--transcripts-snapshot", str(tmp_path / "s.tar")]
    assert compare.main(argv) == compare.EXIT_DIFFER
    assert json.loads(capsys.readouterr().out) == {"historical": {"ok": True, "tasks": 5},
                                                   "live": {"ok": False, "tasks": 3}}
    assert compare.main(["--live"]) == compare.EXIT_DIFFER
    assert json.loads(capsys.readouterr().out) == {"ok": False, "tasks": 3}
    with pytest.raises(SystemExit):
        compare.main([])


def test_bench_fails_when_a_bound_is_exceeded(monkeypatch):
    _fake_runs(monkeypatch, 5.0, [300.0] * 40)
    result = bench.bench(3, 20, 10.0, 250.0)
    assert not result["ok"]
    assert len(result["failures"]) == 2
    _fake_runs(monkeypatch, 50.0, [1.0] * 40)
    result = bench.bench(3, 20, 10.0, 250.0)
    assert not result["ok"]
    assert result["failures"] == ["hook emission p95 50.0 ms > 10.0 ms"]
    _fake_runs(monkeypatch, 5.0, [1.0] * 40)
    assert bench.bench(3, 20, 10.0, 250.0)["ok"]


def test_bench_command_excess_is_p95_over_at_least_20_pairs(monkeypatch):
    with pytest.raises(ValueError):
        bench.bench(1, 19, 10.0, 250.0)
    assert bench.main(["--hook-runs", "1", "--pairs", "19"]) == 2
    _fake_runs(monkeypatch, 1.0, [float(v) for v in range(1, 21)] * 2)
    result = bench.bench(1, 20, 10.0, 250.0)
    assert result["command_excess_p95_ms"] == {" ".join(verb): 19.0 for verb in bench.SEQUENCE}
    assert result["pairs"] == 20
