"""The content-keyed result store and the way the gate uses it (``scripts/lib/result_store.py``).

Difficulty removed: a stored pass must be reused exactly when nothing the test depends on changed. These tests
pin each component of the key (a changed dependency, a new file in a listed directory, a deleted file a test
only stat'ed, the interpreter, a distribution), that a failure is never stored and a test with no stored pass
always runs, and the pytest plugin that leaves the reused tests out. The end-to-end behaviour on a real
suite run is ``gate_speedup_control.py reuse-scenario``.
"""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from lib import gate_retention
from lib import result_store as rs
from lib import suite_gate as gate

TESTS = Path(__file__).resolve().parent
FP = {"dists": [["pytest", "8.0"], ["pytest-xdist", "3.5"]], "git": "git version 2.43.0"}
CAND = "c" * 40
T1, T2 = "scripts/tests/test_a.py::test_one", "scripts/tests/test_a.py::test_two"


def environment(fp=FP):
    return rs.current_environment(fp)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "core"
    (root / "lib").mkdir(parents=True)
    (root / "lib" / "a.py").write_text("A = 1\n")
    (root / "data.txt").write_text("d\n")
    return root


def deps_in(tree_root):
    resolve = rs.tree_resolver(tree_root)
    return [(rs.FILE, "lib/a.py", resolve(rs.FILE, "lib/a.py")),
            (rs.LISTING, "lib", resolve(rs.LISTING, "lib")),
            (rs.PROBE, "gone.txt", resolve(rs.PROBE, "gone.txt"))]


def hits(store, tree_root, ids=(T1,), env=None):
    return store.lookup(ids, env or environment(), rs.tree_resolver(tree_root))


@pytest.fixture
def store(tmp_path):
    with rs.ResultStore(tmp_path / "s" / "results.sqlite") as opened:
        yield opened


def test_pass_is_reused_while_nothing_it_depends_on_changed(store, tree):
    store.put(CAND, environment(), {T1: deps_in(tree)})
    found = hits(store, tree)
    assert found[T1].candidate_sha == CAND


def test_prepared_key_is_byte_compatible_with_old_rows(tree):
    name = T1 + '["ü\\\\",試験]'
    for deps in ([], deps_in(tree)[::-1], [(rs.FILE, 'a,"\\x', "test")]):
        assert rs.compute_key(name, deps, environment()) == rs._sha(
            ["result", name, sorted(deps), environment().digest])


def test_adjacent_equal_deps_share_encoding_but_each_pass_has_its_own_key(store, tree, monkeypatch):
    deps = deps_in(tree)
    other = [(rs.FILE, "lib/a.py", "changed"), *deps[1:]]
    inputs = {T1: [], T2: [], T1 + "[a]": deps, T2 + "[ü]": deps[::-1], T1 + "[b]": other}
    intern = store._interned
    calls = []

    def count(row):
        calls.append(tuple(row))
        return intern(row)

    monkeypatch.setattr(store, "_interned", count)
    assert store.put(CAND, environment(), inputs) == len(inputs)
    for name, row in inputs.items():
        (key, _, blob, *rest), = store._rows(name)
        assert key == rs.compute_key(name, row, environment())
        assert store.stored_deps(blob) == sorted(row)
    assert len(calls) == 3
    assert set(hits(store, tree, inputs)) == set(inputs) - {T1 + "[b]"}
    store.put(CAND, environment(), {T2: other})
    assert len(calls) == 4  # encoding does not outlive its transaction


def test_equal_blobs_share_validation_and_never_share_a_verdict(store, tree, monkeypatch):
    deps = deps_in(tree)
    store.put(CAND, environment(), {T1: deps, T2: deps})
    store._db.execute("UPDATE result SET key=? WHERE test_id=?", (rs.compute_key(T1, deps, environment()), T2))
    inflate = zlib.decompress
    decoded = []

    def count(blob):
        decoded.append(1)
        return inflate(blob)

    monkeypatch.setattr(rs.zlib, "decompress", count)
    assert set(hits(store, tree, (T1, T2))) == {T1}
    assert len(decoded) == 1
    monkeypatch.setattr(rs, "LOOKUP_CACHE_BYTES", 0)
    assert set(hits(store, tree, (T1, T2))) == {T1}
    assert len(decoded) == 3
    visited = []
    assert store.lookup([T1, T2], environment(), lambda k, p: visited.append(p) or "changed") == {}
    assert visited == ["lib/a.py"] and len(decoded) == 4
    assert set(hits(store, tree, (T1, T2))) == {T1}


def test_test_without_a_stored_pass_is_not_a_hit(store, tree):
    store.put(CAND, environment(), {T1: deps_in(tree)})
    assert T2 not in hits(store, tree, (T1, T2))


def test_changed_dependency_changes_the_key_and_the_hit_goes(store, tree):
    deps = deps_in(tree)
    key = rs.compute_key(T1, deps, environment())
    store.put(CAND, environment(), {T1: deps})
    (tree / "lib" / "a.py").write_text("A = 2\n")
    assert rs.compute_key(T1, deps_in(tree), environment()) != key
    assert hits(store, tree) == {}


def test_new_file_in_a_listed_directory_changes_the_key(store, tree):
    store.put(CAND, environment(), {T1: deps_in(tree)})
    (tree / "lib" / "new.py").write_text("")
    assert hits(store, tree) == {}


def test_deleting_a_file_the_test_only_statted_changes_the_key(store, tree):
    (tree / "gone.txt").write_text("x")
    store.put(CAND, environment(), {T1: deps_in(tree)})
    assert T1 in hits(store, tree)
    (tree / "gone.txt").unlink()
    assert hits(store, tree) == {}


def test_environment_index_filters_candidate_ids_and_preserves_old_runs(tmp_path, tree):
    path = tmp_path / "store.sqlite"
    first = environment()
    second = environment({**FP, "git": "git version 2.45.0"})
    absent = environment({**FP, "dists": []})
    deps = deps_in(tree)
    with rs.ResultStore(path) as store:
        store.put("old", first, {T2: deps, T1: deps}, now=1)
        store.put("new", second, {T2: deps}, now=2)
        store._db.execute("DROP INDEX result_by_env_test")  # simulate an earlier writer
    with rs.ResultStore(path, readonly=True) as reader:
        assert reader.test_ids(second) == [T2]
        assert hits(reader, tree, [T2], first)[T2].candidate_sha == "old"
    with rs.ResultStore(path) as store:
        columns = store._db.execute("PRAGMA index_info(result_by_env_test)").fetchall()
        assert [row[2] for row in columns] == ["env", "test_id", "stored_at"]
        assert store.test_ids() == store.test_ids(first) == [T1, T2]
        assert store.test_ids(second) == [T2] and store.test_ids(absent) == []
        assert [hit.candidate_sha for hit in hits(store, tree, [T1, T2], second).values()] == ["new"]
        assert [r["candidate"] for r in store.rows_of(T2)] == ["new", "old"]
        (tree / "lib" / "a.py").write_text("A = 2\n")
        assert not hits(store, tree, store.test_ids(first), first)
        assert not hits(store, tree, store.test_ids(second), second)


def test_changed_interpreter_changes_the_key(monkeypatch, tree):
    deps = deps_in(tree)
    here = rs.compute_key(T1, deps, environment())
    monkeypatch.setattr(sys, "version_info", (3, 11, 0, "final", 0))
    assert rs.compute_key(T1, deps, environment()) != here


def test_a_chmod_with_unchanged_content_changes_the_key_and_the_hit_goes(store, tree):
    (tree / "lib" / "a.py").chmod(0o755)
    deps = deps_in(tree)
    key = rs.compute_key(T1, deps, environment())
    store.put(CAND, environment(), {T1: deps})
    assert T1 in hits(store, tree)
    (tree / "lib" / "a.py").chmod(0o644)
    assert rs.compute_key(T1, deps_in(tree), environment()) != key
    assert hits(store, tree) == {}


def test_changed_distribution_version_changes_the_key_and_the_hit_goes(store, tree):
    store.put(CAND, environment(), {T1: deps_in(tree)})
    newer = {**FP, "dists": [["pytest", "8.0"], ["pytest-xdist", "3.6"]]}
    assert hits(store, tree, env=environment(newer)) == {}
    assert T1 in hits(store, tree)


def test_changed_git_version_changes_the_key(tree):
    other = {**FP, "git": "git version 2.44.0"}
    deps = deps_in(tree)
    assert rs.compute_key(T1, deps, environment()) != rs.compute_key(T1, deps, environment(other))


def test_dependency_order_does_not_matter(tree):
    deps = deps_in(tree)
    assert rs.compute_key(T1, deps, environment()) == rs.compute_key(T1, reversed(deps), environment())


def test_at_most_three_rows_per_test_and_the_older_row_still_matches(store, tree):
    original = deps_in(tree)
    for n in range(4):
        (tree / "data.txt").write_text("x" * (n + 1) + "\n")  # sizes differ: the digest cache keys on (mtime, size)
        resolve = rs.tree_resolver(tree)
        store.put(CAND, environment(), {T1: [*original, (rs.FILE, "data.txt", resolve(rs.FILE, "data.txt"))]},
                  now=100 + n)
    assert len(store.rows_of(T1)) == rs.ROWS_PER_TEST
    (tree / "data.txt").write_text("xxx\n")
    assert T1 in hits(store, tree)


def test_forged_row_drops_a_dependency(store, tree):
    deps = deps_in(tree)
    store.put(CAND, environment(), {T1: deps})
    store.replace_deps(T1, deps[1:], environment())
    (tree / "lib" / "a.py").write_text("A = 3\n")
    assert T1 in hits(store, tree)


def test_store_registers_with_retention_and_eviction_drops_the_whole_entry(tmp_path):
    assert "results" in gate_retention._STORES
    entry = tmp_path / "suite-gate" / "results" / rs.STORE_ENTRY
    with rs.ResultStore(entry / rs.DB_NAME) as opened:
        opened.put(CAND, environment(), {T1: []})
    gate_retention._STORES["results"].evict(entry)
    assert not entry.exists()
    assert gate_retention._STORES["results"].path(tmp_path) == tmp_path / "suite-gate" / "results"


def test_store_path_follows_the_override(monkeypatch, tmp_path):
    assert rs.store_path(tmp_path) == tmp_path / "suite-gate" / "results" / rs.STORE_ENTRY / rs.DB_NAME
    monkeypatch.setenv(rs.STORE_ENV, str(tmp_path / "private.sqlite"))
    assert rs.store_path(tmp_path) == tmp_path / "private.sqlite"


def test_trim_drops_the_least_recently_used_rows(store, tree):
    for n in range(40):
        store.put(CAND, environment(), {f"t{n}": deps_in(tree)}, now=100 + n)
    assert store.trim(max_bytes=0) > 0
    assert store.count() == 0


def test_copy_store_gives_the_same_rows(store, tree, tmp_path):
    store.put(CAND, environment(), {T1: deps_in(tree)})
    rs.copy_store(store.path, tmp_path / "copy" / "results.sqlite")
    with rs.ResultStore(tmp_path / "copy" / "results.sqlite") as copy:
        assert T1 in hits(copy, tree)


def test_rows_naming_the_same_files_share_their_paths_and_digests(store):
    shared = [(rs.FILE, f"lib/m{n}.py", f"{n:064x}") for n in range(400)]
    for n in range(50):
        store.put(CAND, environment(), {f"t{n}": shared})
    assert store.rows_of("t7")[0]["deps"] == sorted(shared)
    assert len(store._db.execute("SELECT 1 FROM digest").fetchall()) == 400
    assert max(len(blob) for (blob,) in store._db.execute("SELECT deps FROM result")) < 2000


def test_stored_deps_reads_only_the_ids_its_row_names_and_a_missing_id_raises(store, tree):
    """The coord and digest tables of a long-lived store hold every id ever interned; a row's
    deps are read by point queries into those tables, never by loading them whole, and a row
    naming an id the tables do not have is unusable rather than silently short."""
    store.put(CAND, environment(), {T1: deps_in(tree)})
    assert store.rows_of(T1)[0]["deps"] == sorted(deps_in(tree))
    forged = zlib.compress(json.dumps([[10 ** 6, 10 ** 6]]).encode())
    with pytest.raises(KeyError):
        store.stored_deps(forged)


def test_a_database_of_another_schema_version_is_opened_empty(store, tree):
    store.put(CAND, environment(), {T1: deps_in(tree)})
    store.set_meta("schema", str(rs.SCHEMA_VERSION - 1))
    with rs.ResultStore(store.path) as reopened:
        assert reopened.count() == 0
        assert reopened.get_meta("schema") == str(rs.SCHEMA_VERSION)


def test_fingerprint_sees_a_distribution_on_the_given_pythonpath(tmp_path):
    dist = tmp_path / "site" / "core_control_dummy-1.0.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: core-control-dummy\nVersion: 1.0\n")
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "site")}
    assert ["core-control-dummy", "1.0"] in rs.fingerprint(env)["dists"]


# ── the gate's side: what is stored after a run ───────────────────────────

def traced(path, ids, always=()):
    path.mkdir(parents=True, exist_ok=True)
    lines = [{"kind": "file", "id": 0, "path": "lib/a.py", "digest": "sha256:aa"}]
    lines += [{"kind": "test", "id": i, "files": [0], "listings": {}, "probes": {},
               "always_rerun": ["git-repo"] if i in always else []} for i in ids]
    (path / "main.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))


def finished_run(tmp_path, collected, failed=(), exit_code=1, hermetic=True):
    lines = [{"kind": "collected", "nodeid": i} for i in collected]
    lines += [{"kind": "report", "nodeid": i, "when": "call", "outcome": "failed" if i in failed else "passed"}
              for i in collected]
    report = tmp_path / "tests.jsonl"
    report.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return gate.SuiteRun(exit_code, tuple(failed), CAND, report_path=str(report), hermetic=hermetic)


def plan_in(tmp_path, hits_=None):
    return gate.ReusePlan(tmp_path / "db" / "r.sqlite", environment(), tmp_path / "trace", tmp_path / "out",
                          hits_ or {})


def test_a_failure_and_an_always_rerun_test_are_never_stored(tmp_path):
    ids = ["t::pass", "t::fail", "t::git"]
    traced(tmp_path / "trace", ids, always={"t::git"})
    plan = plan_in(tmp_path)
    settled = gate.settle_reuse(plan, CAND, finished_run(tmp_path, ids, failed={"t::fail"}))
    with rs.ResultStore(plan.store) as opened:
        assert opened.test_ids() == ["t::pass"]
        assert json.loads(opened.get_meta(rs.ALWAYS_RERUN_META)) == ["t::git"]
        assert json.loads(opened.get_meta(rs.FAILED_META)) == ["t::fail"]
    assert settled.stored_results == 1 and settled.always_rerun_tests == 1 and settled.reuse_active


def test_reuse_group_tracks_complete_inputs_across_hits_and_counts_only_actual_misses(tmp_path):
    plan = plan_in(tmp_path)
    traced(plan.tracer_dir, [T1, T2], always={T2})
    def run(p, ids=(T2, T1), sha=CAND, **changes):
        trial = dataclasses.replace(finished_run(tmp_path, ids, exit_code=0), sandbox_core_sha=sha, **changes)
        return gate.settle_reuse(p, sha, trial)

    cold = run(plan)
    assert len(cold.reuse_group) == 24 and cold.reuse_misses == {"no_candidate": 1, "mandatory": 1}
    assert run(plan, (T1, T2)).reuse_group == cold.reuse_group
    assert run(plan, (T1,)).reuse_group != cold.reuse_group
    assert run(plan, sha="d" * 40).reuse_group != cold.reuse_group
    assert run(dataclasses.replace(plan, selected=True)).reuse_group != cold.reuse_group
    other = dataclasses.replace(plan.environment, interpreter="other")
    assert run(dataclasses.replace(plan, environment=other)).reuse_group != cold.reuse_group
    assert not run(plan, timed_out=True).reuse_group and not run(plan, hermetic=False).reuse_group
    assert run(dataclasses.replace(plan, candidates=frozenset([T1]))).reuse_misses["unmatched_key"] == 1
    prediction = dataclasses.replace(plan, hits={T1: rs.Hit(CAND, "k")})
    assert run(prediction).reuse_misses["executed_hit"] == 1
    (tmp_path / "out.1").write_text(T1 + "\n")
    warm = run(prediction, (T2,))
    assert warm.reuse_group == cold.reuse_group and warm.reuse_misses == {"mandatory": 1}
    assert warm.reused == {T1: CAND}


def test_settle_streams_traces_and_keeps_the_last_occurrence(tmp_path, monkeypatch):
    plan = plan_in(tmp_path)
    ids = ["t::new", "t::blocked", "t::missing"]
    traced(plan.tracer_dir, ids[:2], always={"t::new"})
    # A worker can report an id more than once. Keep the final dependencies
    # and remove a pass if its final trace cannot be reused.
    rows = [
        {"kind": "test", "id": node, "files": [], "listings": {"lib": "dir"},
         "probes": {"later.py": "absent"}, "always_rerun": why}
        for node, why in [("t::new", []), ("t::blocked", ["git-repo"]), ("t::foreign", [])]
    ]
    (plan.tracer_dir / "second.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    monkeypatch.setattr(rs._tracer(), "load_records", lambda *a, **kw: pytest.fail("loaded every trace"))
    settled = gate.settle_reuse(plan, CAND, finished_run(tmp_path, ids, exit_code=0))
    assert settled.stored_results == 1 and settled.always_rerun_tests == 1
    assert settled.always_rerun_reasons == {"git-repo": 1}
    with rs.ResultStore(plan.store) as opened:
        assert opened.test_ids() == ["t::new"]
        hits_ = opened.lookup(ids, environment(), lambda kind, path: {"lib": "dir", "later.py": "absent"}[path])
        assert set(hits_) == {"t::new"}
        assert opened.lookup(ids, environment(), lambda kind, path: "dir") == {}


def test_staged_passes_retain_distinct_digests_after_spilling(tmp_path):
    first = [(rs.PROBE, "maybe.py", "absent"), (rs.LISTING, "lib", "dir")]
    second = [(rs.PROBE, "maybe.py", "sha256:aa"), (rs.LISTING, "lib", "dir")]
    with rs.staged_passes(tmp_path, memory_bytes=1) as batch:
        batch.add(T1, first)
        batch.add(T2, second)
        assert list(batch) == [T1, T2] and len(batch) == 2
        assert batch[T1] == first
        batch.add(T1, [])
        assert batch[T1] == [] and batch[T2] == second
        batch.discard(T1)
        assert set(batch) == {T2}
        with pytest.raises(KeyError):
            batch[T1]
    assert not list(tmp_path.iterdir())


def test_broken_trace_never_publishes_an_earlier_pass(tmp_path):
    plan = plan_in(tmp_path)
    traced(plan.tracer_dir, [T1])
    (plan.tracer_dir / "second.jsonl").write_text('{"kind":')
    settled = gate.settle_reuse(plan, CAND, finished_run(tmp_path, [T1], exit_code=0))
    assert settled.pytest_exit == 0 and not settled.stored_results
    assert "JSONDecodeError" in settled.store_note
    with rs.ResultStore(plan.store) as opened:
        assert not opened.test_ids()


def test_meta_round_trips_and_a_missing_name_is_none(tmp_path):
    with rs.ResultStore(tmp_path / "m.sqlite") as opened:
        assert opened.get_meta("nothing") is None
        opened.set_meta("name", "one")
        opened.set_meta("name", "two")
        assert opened.get_meta("name") == "two"


def test_a_run_that_did_not_finish_stores_nothing(tmp_path):
    traced(tmp_path / "trace", ["t::pass"])
    plan = plan_in(tmp_path)
    run = finished_run(tmp_path, ["t::pass"], exit_code=-9)
    assert gate.settle_reuse(plan, CAND, run).stored_results == 0


def test_a_run_that_was_not_hermetic_stores_nothing_and_says_so(tmp_path):
    traced(tmp_path / "trace", ["t::pass"])
    plan = plan_in(tmp_path)
    settled = gate.settle_reuse(plan, CAND, finished_run(tmp_path, ["t::pass"], exit_code=0, hermetic=False))
    assert settled.stored_results == 0 and "not hermetic" in settled.store_note
    assert not plan.store.exists()


@pytest.mark.parametrize("override", ["default", "explicit", "symlink", "hardlink", "private"])
def test_extra_python_modules_cannot_supply_or_receive_shared_passes(tmp_path, monkeypatch, override):
    common = tmp_path / "git"
    monkeypatch.setattr(gate, "_common_dir", lambda repo: str(common))
    monkeypatch.delenv(rs.STORE_ENV, raising=False)
    shared = rs.store_path(common)
    shared.parent.mkdir(parents=True)
    shared.touch()
    custom = tmp_path / "experiment.sqlite"
    if override == "symlink":
        custom.symlink_to(shared)
    if override == "hardlink":
        custom.hardlink_to(shared)
    if override != "default":
        monkeypatch.setenv(rs.STORE_ENV, str(shared if override == "explicit" else custom))
    monkeypatch.setenv(gate.EXTRA_PYTHONPATH_ENV, str(tmp_path / "local-modules"))
    lookups = []

    def fingerprint(**kwargs):
        lookups.append(True)
        raise ValueError("experiment")

    monkeypatch.setattr(rs, "current_environment", fingerprint)
    plan, note = gate.plan_reuse(tmp_path, tmp_path / "sandbox", {}, tmp_path)
    assert plan is None and "every test runs" in note
    if override == "private":
        assert lookups and "experiment" in note
    else:
        assert not lookups and gate.EXTRA_PYTHONPATH_ENV in note


@pytest.mark.parametrize("error", [zlib.error("bad blob"), KeyError(7), json.JSONDecodeError("x", "", 0)])
def test_a_store_that_fails_on_lookup_costs_the_reuse_not_the_run(monkeypatch, tmp_path, error):
    def failing_lookup(self, ids, environment, resolve, *rest):
        raise error

    monkeypatch.setattr(rs.ResultStore, "lookup", failing_lookup)
    monkeypatch.setattr(gate, "_common_dir", lambda repo: str(tmp_path / "git"))
    plan, note = gate.plan_reuse(tmp_path, tmp_path / "sandbox", {}, tmp_path)
    assert plan is None and "every test runs" in note and type(error).__name__ in note


@pytest.mark.parametrize("error", [zlib.error("bad blob"), KeyError(7)])
def test_a_store_that_fails_on_put_leaves_the_verdict_and_a_note(monkeypatch, tmp_path, error):
    def failing_put(self, sha, environment, passing, **rest):
        raise error

    monkeypatch.setattr(rs.ResultStore, "put", failing_put)
    traced(tmp_path / "trace", ["t::pass"])
    settled = gate.settle_reuse(plan_in(tmp_path), CAND, finished_run(tmp_path, ["t::pass"], exit_code=0))
    assert settled.pytest_exit == 0 and settled.stored_results == 0
    assert "not stored" in settled.store_note and type(error).__name__ in settled.store_note


def test_a_run_of_another_commit_stores_nothing(tmp_path):
    traced(tmp_path / "trace", ["t::pass"])
    plan = plan_in(tmp_path)
    assert gate.settle_reuse(plan, "d" * 40, finished_run(tmp_path, ["t::pass"], exit_code=0)).stored_results == 0


def test_only_ids_the_plugin_left_out_count_as_reused(tmp_path):
    traced(tmp_path / "trace", ["t::ran"])
    plan = plan_in(tmp_path, {"t::gone": rs.Hit("e" * 40, "k"), "t::out": rs.Hit("f" * 40, "k")})
    (tmp_path / "out.123").write_text("t::out\n")
    settled = gate.settle_reuse(plan, CAND, finished_run(tmp_path, ["t::ran"], exit_code=0))
    assert dict(settled.reused) == {"t::out": "f" * 40}


def test_record_lists_every_collected_id_with_its_source(tmp_path):
    traced(tmp_path / "trace", ["t::a", "t::b"])
    plan = plan_in(tmp_path, {"t::c": rs.Hit("e" * 40, "k")})
    (tmp_path / "out.1").write_text("t::c\n")
    run = finished_run(tmp_path, ["t::a", "t::b"], exit_code=0)
    settled = gate.settle_reuse(plan, CAND, run)
    Path(run.report_path).unlink()
    fields = gate.reuse_fields(settled)
    assert fields["test_sources"] == {"t::a": "ran", "t::b": "ran", "t::c": "reused"}
    assert fields["reused_from"] == {"t::c": "e" * 40}
    assert fields["results"]["ran"] == 2 and fields["results"]["reused"] == 1
    assert fields["results"]["always_rerun_reasons"] == {}


def test_a_run_that_left_every_test_out_as_reused_is_a_pass_not_no_tests(tmp_path):
    traced(tmp_path / "trace", [])
    plan = plan_in(tmp_path, {"t::c": rs.Hit("e" * 40, "k")})
    (tmp_path / "out.1").write_text("t::c\n")
    settled = gate.settle_reuse(plan, CAND, finished_run(tmp_path, [], exit_code=5))
    assert settled.pytest_exit == 0
    assert gate.observe(settled, CAND) == gate.Observation()


def test_a_run_that_collected_nothing_and_left_nothing_out_proves_nothing(tmp_path):
    traced(tmp_path / "trace", [])
    settled = gate.settle_reuse(plan_in(tmp_path), CAND, finished_run(tmp_path, [], exit_code=5))
    assert settled.pytest_exit == 5
    assert gate.observe(settled, CAND).reason


def test_suite_uses_one_real_venv_launcher_for_aliases_without_masking_custom_tools(tmp_path, monkeypatch):
    base = tmp_path / "system/bin"
    venv = tmp_path / "env/bin"
    stubs = tmp_path / "tools"
    for folder in (base, venv, stubs):
        folder.mkdir(parents=True)
    for path in (base / "python3", venv / "pytest"):
        path.touch()
        path.chmod(0o755)
    for name in ("python", "python3"):
        (venv / name).symlink_to(base / "python3")
    monkeypatch.setattr(sys, "base_prefix", str(base.parent))
    monkeypatch.setattr(sys, "prefix", str(venv.parent))
    monkeypatch.setattr(sys, "executable", str(venv / "python"))

    def prepared(*dirs):
        env = {"PATH": os.pathsep.join(map(str, dirs))}
        rs.stabilize_suite_inputs(env)
        return env

    activated = prepared(venv, base)
    assert prepared(base) == activated
    assert shutil.which("python3", path=activated["PATH"]) == str(venv / "python3")
    argv = gate.pytest_argv(tmp_path, (), 100)
    assert argv[argv.index("-m") - 1] == str(venv / "python3")
    key = rs.current_environment(FP, activated)
    monkeypatch.setattr(sys, "executable", str(venv / "python3"))
    assert rs.current_environment(FP, prepared(base)) == key
    assert prepared(base, venv)["PATH"] == os.pathsep.join(map(str, (base, venv)))
    for tool in ("python", "python3", "pytest"):
        stub = stubs / tool
        stub.symlink_to(base / "python3")
        explicit = prepared(stubs, base)
        assert explicit["PATH"] == os.pathsep.join(map(str, (stubs, base)))
        assert rs.current_environment(FP, explicit) != key
        stub.unlink()
    (venv / "python3").unlink()
    (venv / "python3").touch()
    monkeypatch.setattr(sys, "executable", str(venv / "python"))
    assert rs.suite_python() == str(venv / "python")
    assert rs.current_environment(FP, activated) != key
    assert prepared(base)["PATH"] == str(base)


def test_sandbox_executes_with_stable_tools_and_keys_the_path_it_actually_uses(tmp_path):
    root = tmp_path / "sandbox"
    codex = tmp_path / ".codex"
    releases = codex / "packages/app-server-daemon/releases"
    first, older = (releases / v / "codex-path" for v in ("current", "old"))
    bundled = tmp_path / "@openai/codex-linux-x64/vendor/platform/codex-path"
    for folder in (first, older, bundled):
        folder.mkdir(parents=True)
        (folder / "rg").touch(mode=0o755)
        (folder / "rg").chmod(0o755)
    preferred = tmp_path / "test-stubs"
    unrelated = tmp_path / "other/tmp/arg0/codex-arg0-private"
    tools = tmp_path / "project-tools"

    def prepared(*entries):
        path = os.pathsep.join(map(str, entries))
        caller = {"PATH": path, "LC_TERMINAL": "editor", "LC_TERMINAL_VERSION": "1", "LC_CTYPE": "C"}
        env = gate.suite_env(root, "/user", root / "failed", (), rs.process_inputs(caller))
        assert caller["PATH"] == path and caller["LC_TERMINAL"] == "editor"
        return env

    a = prepared(preferred, codex / "tmp/arg0-linux/codex-arg0A", first, older, bundled, unrelated, tools, preferred)
    b = prepared(preferred, first, codex / "tmp/arg0/codex-arg0B", unrelated, tools, first)
    assert a["PATH"] == b["PATH"] == os.pathsep.join(map(str, (preferred, first, unrelated, tools)))
    assert "LC_TERMINAL" not in a and "LC_TERMINAL_VERSION" not in a and a["LC_CTYPE"] == "C"
    fp = {"dists": [], "git": "git"}
    key = rs.current_environment(fp, a)
    assert key == rs.current_environment(fp, b)
    other = prepared(tools, first, unrelated, preferred)
    assert rs.current_environment(fp, a) != rs.current_environment(fp, other)
    (first / "rg").unlink()
    fallback = prepared(preferred, first, older, tools)
    assert fallback["PATH"] == os.pathsep.join(map(str, (preferred, older, tools)))
    # The key reflects the supplied child environment, even after a tool disappears.
    assert key == rs.current_environment(fp, a)
    assert key != rs.current_environment(fp, fallback)
    assert prepared(bundled, older, preferred)["PATH"] == os.pathsep.join(map(str, (bundled, preferred)))
    custom = tmp_path / "project/codex-path"
    assert prepared(custom)["PATH"] == str(custom)


def test_sandbox_uses_the_effective_locale_and_preserves_a_specific_lang_without_lc_all():
    for value, expected in (("", "en_US.UTF-8"), ("C", "C")):
        env = {"LANG": "en_US.UTF-8", "LC_ALL": value}
        rs.stabilize_suite_inputs(env)
        assert env["LANG"] == expected


def test_identical_bundled_rg_survives_a_release_change_but_a_new_tool_or_search_order_does_not(
        tmp_path, monkeypatch):
    base = tmp_path / ".codex/packages/app-server-daemon/releases"
    first, second = [base / version / "codex-path" for version in ("first", "second")]
    for folder in (first, second):
        folder.mkdir(parents=True)
        (folder / "rg").write_bytes(b"\x7fELF-first")
        (folder / "rg").chmod(0o755)
        # A first read on a relatime mount changes atime even if the bytes stay put.
        os.utime(folder / "rg", (1, 1))
    preferred = tmp_path / "test-stubs"
    prepared = []

    def run(*dirs):
        root = tmp_path / f"run-{len(prepared)}"
        root.mkdir()
        path = os.pathsep.join(map(str, dirs))
        caller = {"PATH": path}
        env = gate.suite_env(root, "/user", root / "failed", (), caller)
        assert caller == {"PATH": path}
        prepared.append(env)
        tool = Path(shutil.which("rg", path=env["PATH"]))
        assert tool.is_relative_to(root) and not tool.is_symlink()
        return rs.current_environment(FP, env), tool

    a, frozen = run(preferred, first, second)
    b, _ = run(preferred, second, first)
    assert a == b
    c, _ = run(second, preferred)
    assert c != a
    (first / "rg").write_bytes(b"\x7fELF-other")
    assert frozen.read_bytes() == b"\x7fELF-first"
    assert rs.current_environment(FP, prepared[0]) == a
    assert run(preferred, first)[0] != a
    assert run(preferred, second)[0] == a
    for name in rs.process_inputs(os.environ):
        monkeypatch.delenv(name)
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (preferred, second))))
    monkeypatch.setattr(rs, "fingerprint", lambda env: FP)
    assert rs.current_environment() == b


@pytest.mark.parametrize("kind", ["sibling", "link", "wrapper", "occupied", "huge"])
def test_unknown_bundles_and_existing_destinations_keep_the_original_path(tmp_path, kind):
    src = tmp_path / "@openai/codex-linux-x64/vendor/platform/codex-path"
    src.mkdir(parents=True)
    tool = src / "rg"
    tool.write_bytes(b"\x7fELF-first")
    tool.chmod(0o755)
    root = tmp_path / "private"
    root.mkdir()
    if kind == "sibling":
        (src / "other").touch()
    elif kind == "link":
        tool.rename(tmp_path / "target")
        tool.symlink_to(tmp_path / "target")
    elif kind == "wrapper":
        tool.write_bytes(b"#!/bin/sh\nexit 1\n")
    elif kind == "huge":
        with tool.open("ab") as out:
            out.truncate(128 << 20)
    else:
        (root / "suite-rg").symlink_to(tmp_path, target_is_directory=True)
    env = gate.suite_env(root, "/user", root / "failed", (), {"PATH": str(src)})
    assert env["PATH"] == str(src)
    assert not (tmp_path / "rg").exists()


def test_isolated_process_inputs_are_bounded_and_only_their_digest_enters_the_key(tmp_path):
    fp = {"dists": [], "git": "git"}
    path = str(tmp_path / "empty-tools")
    env = {"TZ": "UTC", "LC_CTYPE": "C", "PATH": path, "SESSION_EXAMPLE": "one"}
    assert rs.process_inputs(env) == {"TZ": "UTC", "LC_CTYPE": "C", "PATH": path}
    first = rs.current_environment(fp, env)
    assert first == rs.current_environment(fp, {**env, "SESSION_EXAMPLE": "two"})
    assert path not in repr(first)
    for key in ("TZ", "LC_CTYPE", "PATH"):
        assert first.digest != rs.current_environment(fp, {**env, key: "changed"}).digest


def test_suite_env_forwards_only_the_opt_in_extra_pythonpath(tmp_path):
    base = {"PYTHONPATH": "/elsewhere", rs.STORE_ENV: "/x", gate.EXTRA_PYTHONPATH_ENV: "/extra"}
    env = gate.suite_env(tmp_path, "/u", tmp_path / "f", (), base)
    assert env["PYTHONPATH"] == f"{tmp_path / 'plugin'}{os.pathsep}/extra"
    assert rs.STORE_ENV not in env and gate.EXTRA_PYTHONPATH_ENV not in env
    plain = gate.suite_env(tmp_path, "/u", tmp_path / "f", (), {"PYTHONPATH": "/elsewhere"})
    assert plain["PYTHONPATH"] == str(tmp_path / "plugin")


# ── the plugin ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["full", "untraced", "selected", "explicit", "shuffle", "keyword", "marker"])
def test_only_a_traced_full_suite_runs_marked_cases_first_without_changing_coverage(tmp_path, monkeypatch, mode):
    from types import SimpleNamespace

    import result_reuse_plugin as plugin

    ids = tmp_path / "ids"
    ids.write_text("cached\nremoved\n")
    monkeypatch.setenv(plugin.IDS_ENV, str(ids))
    monkeypatch.setenv(plugin.OUT_ENV, str(tmp_path / "out"))
    monkeypatch.setenv("CORE_DEP_TRACER", "0" if mode == "untraced" else "1")
    monkeypatch.setenv("CORE_RESULT_REUSE_SELECTED", "1" if mode == "selected" else "0")
    options = {"shuffle": {"--core-shuffle-seed": 0}, "keyword": {"keyword": "a"},
               "marker": {"markexpr": "not slow"}}.get(mode, {})
    dropped = []
    config = SimpleNamespace(args=["scripts/tests/test_a.py"] if mode == "explicit" else ["scripts/tests"],
                             getoption=options.get,
                             hook=SimpleNamespace(pytest_deselected=lambda items: dropped.extend(items)))

    def item(name, early=False):
        mark = pytest.mark.core_trace_first.mark if early else None
        return SimpleNamespace(nodeid=name, iter_markers=lambda: [mark] if mark else [],
                               get_closest_marker=lambda key: mark if key == "core_trace_first" else None)

    items = [item("a"), item("one", True), item("cached", True), item("b"), item("two", True)]
    plugin.pytest_collection_modifyitems(config, items)
    expected = ["one", "two", "a", "b"] if mode == "full" else ["a", "one", "b", "two"]
    assert [i.nodeid for i in items] == expected
    assert [i.nodeid for i in dropped] == ["cached"]
    assert (tmp_path / f"out.{os.getpid()}").read_text() == "cached\n"


def test_plugin_leaves_out_the_named_tests_and_writes_the_ones_it_left_out(tmp_path):
    (tmp_path / "test_x.py").write_text("def test_a(): pass\n\ndef test_b(): assert False\n")
    ids = tmp_path / "ids.txt"
    ids.write_text("test_x.py::test_b\ntest_x.py::test_removed\n")
    env = {**os.environ, "PYTHONPATH": str(TESTS), "CORE_RESULT_REUSE_IDS": str(ids),
           "CORE_RESULT_REUSE_OUT": str(tmp_path / "out"), "PYTEST_ADDOPTS": ""}
    env.pop("CORE_TEST_REPORT", None)
    # With -c /dev/null pytest otherwise walks ancestors of the test up to
    # the filesystem root, including the machine's shared temporary directory.
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "result_reuse_plugin", "-p", "no:cacheprovider",
                           "--rootdir", str(tmp_path), "--confcutdir", str(tmp_path),
                           "-c", os.devnull, str(tmp_path / "test_x.py")],
                          cwd=tmp_path, env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout
    assert "1 passed, 1 deselected" in proc.stdout
    left_out = [line for part in tmp_path.glob("out.*") for line in part.read_text().splitlines()]
    assert left_out == ["test_x.py::test_b"]


def test_plugin_does_nothing_without_the_gate_variables(tmp_path):
    (tmp_path / "test_x.py").write_text("def test_a(): pass\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CORE_RESULT")}
    env["PYTHONPATH"] = str(TESTS)
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "result_reuse_plugin", "-p", "no:cacheprovider",
                           "--rootdir", str(tmp_path), "--confcutdir", str(tmp_path),
                           "-c", os.devnull, str(tmp_path / "test_x.py")],
                          cwd=tmp_path, env=env, capture_output=True, text=True)
    assert proc.returncode == 0 and "1 passed" in proc.stdout and not list(tmp_path.glob("out.*"))
