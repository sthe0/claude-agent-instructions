"""Pre-land suite gate: classification, baseline subtraction, record binding, exemption, pre-push hook.

Hermetic: every repository is a throwaway clone of a throwaway bare remote under tmp_path, and the
suite runner is always a stub - no test runs the repository's suite or builds a real sandbox. The
only real child processes are tiny: the process-group helper and the pytest plugin on a two-file
temporary project.
"""
import importlib.util
import inspect
import io
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from lib import flake_list
from lib import landing_gate as shared
from lib import suite_gate as gate
from sample_changes import MEMORY_INDEX_PATH, MEMORY_LEAF_PATH

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = SCRIPTS_DIR.parent
CLI_PATH = SCRIPTS_DIR / "suite-gate.py"
NOW = "2026-10-26T00:00:00Z"
ZEROS = "0" * 40
SHA_A, SHA_B = "a" * 40, "b" * 40
PUSH_RIGHTS = re.compile(shared.PUSH_RIGHTS_PATTERN, re.IGNORECASE)


# ── fixtures ──────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _private_slots(tmp_path_factory, monkeypatch):
    """The runner's worker slots come from a directory of this test, never the machine's or an enclosing run's."""
    from lib import test_slots

    monkeypatch.setenv(test_slots.DIR_ENV, str(tmp_path_factory.mktemp("slots")))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    monkeypatch.delenv(gate.XDIST_WORKERS_ENV, raising=False)


@pytest.fixture(autouse=True)
def _no_hermetic_runner(monkeypatch):
    """These tests stub pytest's process; the hermetic wrapper has its own tests (test_suite_gate_hermetic.py)."""
    monkeypatch.setattr(gate, "hermetic_unavailable", lambda: "off in these tests")


def git(repo, *args, check=True):
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout.strip()


def commit(repo, files, message="change"):
    for rel, content in files.items():
        path = Path(repo) / rel
        if content is None:
            git(repo, "rm", "-q", "--", rel)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        git(repo, "add", "--", rel)
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@dataclass
class Call:
    sha: str
    select: tuple
    root: Path
    timeout_s: int


class FakeRunner:
    """Stands in for the sandbox + pytest edge: failed ids per sha, or a ready SuiteRun."""

    def __init__(self, by_sha, rerun_fail=None):
        self.by_sha = by_sha
        self.rerun_fail = rerun_fail
        self.calls = []

    def __call__(self, repo, sha, root, *, select, timeout_s):
        self.calls.append(Call(sha, tuple(select), Path(root), timeout_s))
        spec = self.by_sha[sha]
        if isinstance(spec, gate.SuiteRun):
            return spec
        ids = tuple(spec)
        if select:
            pool = ids if self.rerun_fail is None else tuple(i for i in ids if i in self.rerun_fail)
            ids = tuple(i for i in select if i in pool)
            return rerun_run(root, sha, select, ids)
        return ok_run(sha, ids)

    def shas(self):
        return [c.sha for c in self.calls]


def rerun_run(root, sha, select, failed=()):
    """A rerun of ``select`` that reports every selected id, ``failed`` of them failed, the rest passed."""
    path = Path(root) / gate.REPORT_NAME
    lines = [{"kind": "collected", "nodeid": i} for i in select]
    lines += [{"kind": "report", "nodeid": i, "when": "call", "outcome": "failed" if i in failed else "passed"}
              for i in select]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return gate.SuiteRun(1 if failed else 0, tuple(failed), sha, log_tail="log line\n", report_path=str(path))


def ok_run(sha, ids=(), **kwargs):
    return gate.SuiteRun(1 if ids else 0, tuple(ids), sha, log_tail="log line\n", **kwargs)


@dataclass
class World:
    root: Path
    remote: Path
    work: Path
    base: str
    sandbox: Path
    counter: int = 0

    @property
    def common(self):
        return self.work / ".git"

    def head(self):
        return git(self.work, "rev-parse", "HEAD")

    def code_commit(self):
        self.counter += 1
        return commit(self.work, {"scripts/foo.py": f"x = {self.counter}\n"}, "code")

    def docs_commit(self):
        self.counter += 1
        return commit(self.work, {"docs/a.md": f"doc {self.counter}\n", "memory-global/m.md": f"m {self.counter}\n"}, "docs")

    def advance_remote(self):
        self.counter += 1
        other = self.root / f"other{self.counter}"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(other)], check=True, capture_output=True)
        commit(other, {"docs/new.md": f"n{self.counter}\n"}, "remote moves")
        git(other, "push", "-q", "origin", "main")
        git(self.work, "fetch", "-q", "origin")
        return git(self.work, "rev-parse", "origin/main")

    def run(self, runner, candidate=None, tip=None, **kwargs):
        return gate.run_suite(
            self.work, candidate or self.head(), tip or self.base, runner=runner,
            timeout_s=kwargs.pop("timeout_s", 60), clock=lambda: NOW, sandbox_parent=self.sandbox, **kwargs,
        )

    def store(self, record, key=None):
        shared.write_record(self.common, gate.RECORD_DIR, key or record["candidate_sha"], record)

    def stored(self, sha):
        return shared.load_record(self.common, gate.RECORD_DIR, sha)

    def decide(self, candidate=None, tip=None):
        return gate.landing_decision(self.work, candidate or self.head(), tip or self.base)


def build_world(tmp_path, monkeypatch, with_gate=True):
    monkeypatch.chdir(tmp_path)
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Suite Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "suite@example.invalid")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    git(work, "remote", "add", "origin", str(remote))
    files = {
        "CLAUDE.md": "rules\n", "README.md": "readme\n", "docs/a.md": "doc\n", "memory-global/m.md": "mem\n",
        "scripts/foo.py": "x = 0\n",
    }
    if with_gate:
        files[gate.GATE_SCRIPT] = "#!/usr/bin/env python3\n"
    base = commit(work, files, "initial")
    git(work, "push", "-q", "origin", "main")
    sandbox = tmp_path / "sandboxes"
    sandbox.mkdir()
    return World(tmp_path, remote, work, base, sandbox)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return build_world(tmp_path, monkeypatch)


@pytest.fixture
def world_no_gate(tmp_path, monkeypatch):
    return build_world(tmp_path, monkeypatch, with_gate=False)


_UNSPECIFIED = object()  # an exit the caller did not choose: the one its status stands for


def make_record(candidate, tip, *, status=gate.PASS, new=(), reason="", waiver=None, sandbox=None,
                pytest_exit=_UNSPECIFIED, unfinished=(), reruns=None, baseline_failures=()):
    """A record as the gate writes one: it says how its test command exited, and for each id it
    left unfinished what became of it. A pass names a command that finished (exit 0 or 1)."""
    return {
        "schema": gate.SCHEMA,
        "candidate_sha": candidate,
        "base_sha": tip,
        "sandbox_core_sha": sandbox or candidate,
        "status": status,
        "pytest_exit": pytest_exit if pytest_exit is not _UNSPECIFIED else (0 if status == gate.PASS else 1),
        "unfinished": list(unfinished),
        "baseline_failures": list(baseline_failures),
        "reruns": dict(reruns or {}),
        "new_failures": list(new),
        "unavailable_reason": reason,
        "waiver": waiver,
    }


WAIVER = {"reason": "pytest host offline", "at": NOW}
FAILED_A, FAILED_B = "scripts/tests/test_x.py::test_a", "scripts/tests/test_x.py::test_b"


def push_line(local_sha, remote_sha, ref="refs/heads/main"):
    return f"{ref} {local_sha} refs/heads/main {remote_sha}"


# ── exemption: derived from git's path list only ──────────────────────────

@pytest.mark.parametrize("path", ["docs/a.md", "docs/deep/b.md", MEMORY_INDEX_PATH, MEMORY_LEAF_PATH])
def test_exempt_paths_are_markdown_under_the_two_trees(path):
    assert gate.is_exempt_path(path)


@pytest.mark.parametrize("path", [
    "", "README.md", "CLAUDE.md", "docs/tool.py", "memory-global/x.json", "scripts/docs/a.md", "docs/a.md.py",
    "docs/../scripts/x.md", "docs/./a.md", "docs//a.md", "/docs/a.md", "docsx/a.md", "docs.md",
])
def test_everything_else_is_not_exempt(path):
    assert not gate.is_exempt_path(path)


def test_a_python_file_under_docs_is_not_an_exempt_path():
    assert not gate.is_exempt_path("docs/tool.py")
    assert not gate.is_exempt_path("memory-global/hook.sh")


def test_markdown_at_the_top_level_is_not_an_exempt_path():
    assert not gate.is_exempt_path("README.md")
    assert not gate.is_exempt_path("CLAUDE.md")


def test_a_docs_and_memory_only_landing_is_exempt_with_its_files_listed(world):
    cand = world.docs_commit()
    scope, files = gate.landing_scope(world.work, world.base, cand)
    assert scope == gate.EXEMPT
    assert files == ["docs/a.md", "memory-global/m.md"]


def test_one_code_file_among_docs_makes_the_landing_required(world):
    commit(world.work, {"docs/a.md": "changed\n", "scripts/foo.py": "y = 1\n"}, "mixed")
    assert gate.landing_scope(world.work, world.base, world.head()) == (gate.REQUIRED, [])


def test_a_non_markdown_file_under_docs_is_required(world):
    cand = commit(world.work, {"docs/tool.py": "x = 1\n"}, "tool")
    assert gate.landing_scope(world.work, world.base, cand)[0] == gate.REQUIRED


def test_markdown_outside_the_two_trees_is_required(world):
    cand = commit(world.work, {"README.md": "changed\n"}, "readme")
    assert gate.landing_scope(world.work, world.base, cand)[0] == gate.REQUIRED
    cand = commit(world.work, {"CLAUDE.md": "changed\n"}, "claude")
    assert gate.landing_scope(world.work, world.base, cand)[0] == gate.REQUIRED


def test_moving_a_code_file_into_docs_is_required_because_both_sides_count(world):
    git(world.work, "mv", "scripts/foo.py", "docs/foo.md")
    git(world.work, "commit", "-q", "-m", "move")
    assert gate.landing_scope(world.work, world.base, world.head())[0] == gate.REQUIRED


def test_deleting_a_code_file_beside_a_doc_edit_is_required(world):
    cand = commit(world.work, {"scripts/foo.py": None, "docs/a.md": "changed\n"}, "delete and edit")
    assert gate.landing_scope(world.work, world.base, cand)[0] == gate.REQUIRED


def test_a_landing_that_changes_no_path_is_not_exempt(world):
    cand = commit(world.work, {}, "empty")
    assert gate.landing_exemption(world.work, world.base, cand) is None
    assert gate.landing_scope(world.work, world.base, cand)[0] == gate.REQUIRED


def test_a_repository_without_the_gate_script_is_not_gated(world_no_gate):
    cand = world_no_gate.code_commit()
    assert gate.landing_scope(world_no_gate.work, world_no_gate.base, cand)[0] == shared.NOT_REQUIRED


def test_the_gate_binds_when_only_the_candidate_adds_the_script(world_no_gate):
    cand = commit(world_no_gate.work, {gate.GATE_SCRIPT: "#!/usr/bin/env python3\n"}, "add gate")
    assert gate.gate_applies(world_no_gate.work, world_no_gate.base, cand)


def test_no_caller_can_claim_an_exemption():
    entry_points = [gate.landing_decision, gate.evaluate_landing, gate.run_suite, gate.landing_scope,
                    gate.landing_exemption, gate.prepush_decision, gate.record_admits, gate.waive_record,
                    gate.default_runner, gate.gate_applies, gate.suite_status]
    for fn in entry_points:
        assert not any("exempt" in name for name in inspect.signature(fn).parameters), fn.__name__
    assert not any("exempt" in field for field in gate.SuiteRun.__dataclass_fields__)
    cli = _cli()
    parser = cli.build_parser()
    options = {opt for action in parser._actions for opt in action.option_strings}
    for sub in parser._subparsers._group_actions[0].choices.values():
        options |= {opt for action in sub._actions for opt in action.option_strings}
    assert not any("exempt" in opt for opt in options)


def test_a_record_cannot_declare_an_exemption(world):
    cand = world.code_commit()
    record = make_record(cand, world.base, status=gate.FAIL, new=[FAILED_A])
    record.update(exempt=True, scope="exempt", exemption=["scripts/foo.py"])
    world.store(record)
    decision = world.decide(cand)
    assert not decision.admitted and decision.kind == shared.REFUSED


def test_a_docs_only_landing_needs_no_record(world):
    cand = world.docs_commit()
    decision = world.decide(cand)
    assert decision.admitted and decision.kind == gate.EXEMPT
    assert "docs/a.md" in decision.line and "memory-global/m.md" in decision.line


def test_the_exempt_line_lists_every_file_untruncated(world):
    files = {f"docs/gen/f{i}.md": f"{i}\n" for i in range(30)}
    cand = commit(world.work, files, "many docs")
    line = world.decide(cand).line
    assert all(f in line for f in files)


def test_a_repository_without_the_gate_is_reported_not_required(world_no_gate):
    cand = world_no_gate.code_commit()
    decision = gate.landing_decision(world_no_gate.work, cand, world_no_gate.base)
    assert decision.admitted and decision.kind == shared.NOT_REQUIRED
    assert decision.line.startswith("SUITE: not required")


def test_a_subdirectory_of_the_repository_does_not_hide_the_gate(world):
    cand = world.code_commit()
    decision = gate.landing_decision(world.work / "scripts", cand, world.base)
    assert not decision.admitted and decision.kind == shared.REFUSED
    assert "no suite record" in decision.line


# ── classification of one suite run ───────────────────────────────────────

def test_a_clean_exit_zero_is_clean():
    assert gate.classify(ok_run(SHA_A), SHA_A) == ((), "")


def test_exit_one_with_recorded_ids_yields_the_sorted_unique_ids():
    run = ok_run(SHA_A, (FAILED_B, FAILED_A, FAILED_B))
    assert gate.classify(run, SHA_A) == ((FAILED_A, FAILED_B), "")


def test_exit_one_without_a_recorded_failure_is_unavailable():
    ids, reason = gate.classify(gate.SuiteRun(1, (), SHA_A), SHA_A)
    assert ids == () and "recorder saw no failed test" in reason


def test_exit_zero_with_recorded_failures_is_unavailable():
    ids, reason = gate.classify(gate.SuiteRun(0, (FAILED_A,), SHA_A), SHA_A)
    assert ids == () and reason


def test_a_pytest_usage_error_exit_is_unavailable():
    ids, reason = gate.classify(gate.SuiteRun(2, (), SHA_A), SHA_A)
    assert ids == () and reason.startswith("pytest exited 2")


@pytest.mark.parametrize("code", [2, 3, 4, 5, 126, 137, None])
def test_any_other_exit_code_is_unavailable(code):
    ids, reason = gate.classify(gate.SuiteRun(code, (), SHA_A), SHA_A)
    assert ids == () and reason.startswith("pytest exited")


def test_a_timed_out_run_is_unavailable_whatever_it_recorded():
    ids, reason = gate.classify(gate.SuiteRun(1, (FAILED_A,), SHA_A, timed_out=True), SHA_A)
    assert ids == () and "timeout" in reason


def test_a_failed_sandbox_build_is_unavailable():
    ids, reason = gate.classify(gate.SuiteRun(None, build_ok=False, detail="exit 3"), SHA_A)
    assert ids == () and "build failed" in reason and "exit 3" in reason


def test_a_missing_xdist_is_unavailable():
    ids, reason = gate.classify(gate.SuiteRun(0, (), SHA_A, xdist_ok=False), SHA_A)
    assert ids == () and "xdist" in reason


def test_a_sandbox_built_from_another_commit_is_unavailable():
    ids, reason = gate.classify(ok_run(SHA_B), SHA_A)
    assert ids == () and "not the commit under test" in reason


def test_subtract_is_by_node_id():
    assert gate.subtract([FAILED_B, FAILED_A], [FAILED_A]) == [FAILED_B]
    assert gate.subtract([FAILED_A], []) == [FAILED_A]
    assert gate.subtract([], [FAILED_A]) == []


def test_status_precedence_is_fail_then_unavailable_then_pass():
    assert gate.derive_status([FAILED_A], "reason") == gate.FAIL
    assert gate.derive_status([], "reason") == gate.UNAVAILABLE
    assert gate.derive_status([], "") == gate.PASS


# ── candidate run, tip baseline, rerun ────────────────────────────────────

def test_a_clean_candidate_passes_without_building_a_baseline(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: ()})
    out = world.run(runner)
    assert out.record["status"] == gate.PASS and out.decision.admitted
    assert runner.shas() == [cand]
    assert out.record["baseline_cache"] == "none"
    assert not (world.common / gate.BASELINE_DIR).exists()


def test_a_failure_the_tip_also_has_does_not_block(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A,), world.base: (FAILED_A,)})
    out = world.run(runner)
    assert out.record["status"] == gate.PASS and out.decision.admitted
    assert out.record["new_failures"] == [] and out.record["baseline_cache"] == "built"
    assert runner.shas() == [cand, world.base]


def test_a_new_failure_blocks_and_is_named(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A,), world.base: ()})
    out = world.run(runner)
    assert out.record["status"] == gate.FAIL and not out.decision.admitted
    assert out.record["new_failures"] == [FAILED_A]
    assert FAILED_A in out.decision.line and out.decision.line.startswith("SUITE: REFUSED")


def test_only_the_failures_absent_on_the_tip_are_new(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A, FAILED_B), world.base: (FAILED_A,)})
    out = world.run(runner)
    assert out.record["new_failures"] == [FAILED_B]
    assert out.record["baseline_failures"] == [FAILED_A]
    assert out.record["candidate_failures"] == [FAILED_A, FAILED_B]


def test_the_baseline_is_built_from_the_tips_own_tree_and_never_from_the_candidate(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A, FAILED_B), world.base: (FAILED_A,)})
    world.run(runner)
    baseline = shared.load_record(world.common, gate.BASELINE_DIR, world.base)
    assert baseline["failures"] == [FAILED_A] and baseline["tip_sha"] == world.base
    assert baseline["sandbox_core_sha"] == world.base
    assert [(c.sha, c.select) for c in runner.calls][1] == (world.base, ())


def test_the_baseline_gets_its_own_sandbox_root(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A,), world.base: ()})
    world.run(runner)
    assert runner.calls[0].root != runner.calls[1].root


def test_a_new_failure_is_rerun_twice_in_the_candidates_sandbox(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A,), world.base: ()})
    world.run(runner)
    first, _, round_one, round_two = runner.calls
    for rerun in (round_one, round_two):
        assert (rerun.sha, rerun.select, rerun.root) == (cand, (FAILED_A,), first.root)


def test_both_reruns_hold_every_new_id_in_one_process_each(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A, FAILED_B), world.base: ()}, rerun_fail={FAILED_A})
    world.run(runner)
    assert [c.select for c in runner.calls[2:]] == [(FAILED_A, FAILED_B)] * 2


def test_a_new_failure_that_passes_both_reruns_is_unconfirmed_and_passes(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A,), world.base: ()}, rerun_fail=set())
    out = world.run(runner)
    assert out.record["status"] == gate.PASS and out.decision.admitted
    assert out.record["unconfirmed"] == [FAILED_A] and out.record["new_failures"] == []
    assert out.record["reruns"][FAILED_A] == {"first_run": "failed", "failed_rounds": [], "result": "unconfirmed"}


def test_an_unconfirmed_id_is_appended_to_the_journal_with_its_binding(world):
    cand = world.code_commit()
    world.run(FakeRunner({cand: (FAILED_A,), world.base: ()}, rerun_fail=set()))
    (entry,) = flake_list.read_entries(flake_list.journal_path(world.common))
    assert (entry["test"], entry["candidate"], entry["tip"]) == (FAILED_A, cand, world.base)
    assert entry["id"] and entry["at"]


def test_a_confirmed_failure_is_not_journaled_but_its_unconfirmed_neighbour_is(world):
    cand = world.code_commit()
    world.run(FakeRunner({cand: (FAILED_A, FAILED_B), world.base: ()}, rerun_fail={FAILED_A}))
    assert [e["test"] for e in flake_list.read_entries(flake_list.journal_path(world.common))] == [FAILED_B]


def test_a_failure_of_the_second_rerun_alone_confirms_it(world):
    cand = world.code_commit()

    class SecondRoundFails(FakeRunner):
        def __call__(self, repo, sha, root, *, select, timeout_s):
            run = super().__call__(repo, sha, root, select=select, timeout_s=timeout_s)
            if select and len([c for c in self.calls if c.select]) == 1:
                return rerun_run(root, sha, select)
            return run

    out = world.run(SecondRoundFails({cand: (FAILED_A,), world.base: ()}))
    assert out.record["status"] == gate.FAIL and out.record["new_failures"] == [FAILED_A]
    assert out.record["reruns"][FAILED_A]["failed_rounds"] == [2]


def test_an_unjournalable_flake_does_not_change_the_verdict(world, monkeypatch):
    cand = world.code_commit()
    (world.root / "a-file").write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv(flake_list.JOURNAL_ENV, str(world.root / "a-file" / "journal.jsonl"))
    out = world.run(FakeRunner({cand: (FAILED_A,), world.base: ()}, rerun_fail=set()))
    assert out.record["status"] == gate.PASS


def test_a_confirmed_failure_blocks_even_when_another_did_not_repeat(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A, FAILED_B), world.base: ()}, rerun_fail={FAILED_A})
    out = world.run(runner)
    assert out.record["status"] == gate.FAIL
    assert out.record["new_failures"] == [FAILED_A] and out.record["unconfirmed"] == [FAILED_B]


def test_a_rerun_that_cannot_finish_is_unavailable(world):
    cand = world.code_commit()

    class Runner(FakeRunner):
        def __call__(self, repo, sha, root, *, select, timeout_s):
            if select:
                self.calls.append(Call(sha, tuple(select), Path(root), timeout_s))
                return gate.SuiteRun(None, timed_out=True)
            return super().__call__(repo, sha, root, select=select, timeout_s=timeout_s)

    out = world.run(Runner({cand: (FAILED_A,), world.base: ()}))
    assert out.record["status"] == gate.UNAVAILABLE and "rerun" in out.record["unavailable_reason"]


def test_the_baseline_is_cached_by_tip_across_candidates(world):
    first = world.code_commit()
    runner = FakeRunner({first: (FAILED_A,), world.base: (FAILED_A,)})
    assert world.run(runner).record["baseline_cache"] == "built"
    second = world.code_commit()
    runner.by_sha[second] = (FAILED_A,)
    out = world.run(runner)
    assert out.record["baseline_cache"] == "hit" and out.record["status"] == gate.PASS
    assert runner.shas().count(world.base) == 1


def test_a_baseline_stored_under_the_tip_but_made_for_another_tip_is_not_used(world):
    cand = world.code_commit()
    shared.write_record(world.common, gate.BASELINE_DIR, world.base, {
        "schema": gate.BASELINE_SCHEMA, "tip_sha": SHA_B, "sandbox_core_sha": world.base,
        "status": gate.COMPLETE, "failures": [FAILED_A],
    })
    runner = FakeRunner({cand: (FAILED_A,), world.base: ()})
    out = world.run(runner)
    assert out.record["baseline_cache"] == "built" and out.record["status"] == gate.FAIL
    assert world.base in runner.shas()


def test_a_baseline_made_for_another_tip_is_not_usable():
    record = {"schema": gate.BASELINE_SCHEMA, "tip_sha": SHA_B, "sandbox_core_sha": SHA_A,
              "status": gate.COMPLETE, "failures": []}
    assert not gate.usable_baseline(record, SHA_A)


@pytest.mark.parametrize("change", [
    {"schema": "other/v1"}, {"status": gate.UNAVAILABLE}, {"tip_sha": SHA_B}, {"sandbox_core_sha": SHA_B},
    {"failures": "not-a-list"},
])
def test_a_baseline_record_is_usable_only_when_complete_and_for_this_tip(change):
    good = {"schema": gate.BASELINE_SCHEMA, "tip_sha": SHA_A, "sandbox_core_sha": SHA_A,
            "status": gate.COMPLETE, "failures": []}
    assert gate.usable_baseline(good, SHA_A)
    assert not gate.usable_baseline({**good, **change}, SHA_A)
    assert not gate.usable_baseline(None, SHA_A)


def test_an_unavailable_baseline_makes_the_candidate_unavailable_and_is_not_reused(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A,), world.base: gate.SuiteRun(None, timed_out=True)})
    out = world.run(runner)
    assert out.record["status"] == gate.UNAVAILABLE and "baseline is unavailable" in out.record["unavailable_reason"]
    baseline = shared.load_record(world.common, gate.BASELINE_DIR, world.base)
    assert baseline["status"] == gate.UNAVAILABLE
    runner.by_sha[world.base] = ()
    assert world.run(runner).record["baseline_cache"] == "built"


def test_a_candidate_run_that_times_out_is_unavailable_and_runs_no_baseline(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: gate.SuiteRun(None, timed_out=True)})
    out = world.run(runner)
    assert out.record["status"] == gate.UNAVAILABLE and runner.shas() == [cand]


def test_a_bad_pytest_exit_is_unavailable_not_pass(world):
    cand = world.code_commit()
    out = world.run(FakeRunner({cand: gate.SuiteRun(2, (), cand)}))
    assert out.record["status"] == gate.UNAVAILABLE and not out.decision.admitted


def test_a_failing_pytest_exit_without_recorded_failures_is_not_a_pass(world):
    cand = world.code_commit()
    out = world.run(FakeRunner({cand: gate.SuiteRun(1, (), cand)}))
    assert out.record["status"] == gate.UNAVAILABLE and not out.decision.admitted


def test_a_timeout_cannot_turn_recorded_failures_into_a_verdict(world):
    cand = world.code_commit()
    out = world.run(FakeRunner({cand: gate.SuiteRun(1, (FAILED_A,), cand, timed_out=True), world.base: ()}))
    assert out.record["status"] == gate.UNAVAILABLE and out.record["new_failures"] == []


def test_the_timeout_reaches_every_runner_call(world):
    cand = world.code_commit()
    runner = FakeRunner({cand: (FAILED_A,), world.base: ()})
    world.run(runner, timeout_s=77)
    assert {c.timeout_s for c in runner.calls} == {77}


def test_a_candidate_that_does_not_contain_the_tip_is_refused_before_any_run(world):
    cand = world.code_commit()
    tip = world.advance_remote()
    runner = FakeRunner({cand: ()})
    with pytest.raises(shared.GateError) as err:
        world.run(runner, tip=tip)
    assert err.value.refused and runner.calls == []


@pytest.mark.parametrize("store", ["unset", "live"])
def test_the_key_exclusion_refuses_the_run_unless_the_store_is_a_private_copy(world, monkeypatch, store):
    from lib import catalogue_key
    from lib import result_store

    monkeypatch.setenv(catalogue_key.EXCLUDE_ENV, "scripts/lib/target.py")
    if store == "unset":
        monkeypatch.delenv(result_store.STORE_ENV, raising=False)
    else:
        live = result_store.results_dir(Path(world.common)) / result_store.STORE_ENTRY / result_store.DB_NAME
        monkeypatch.setenv(result_store.STORE_ENV, str(live.parent / ".." / live.parent.name / live.name))
    cand = world.code_commit()
    runner = FakeRunner({cand: ()})
    with pytest.raises(shared.GateError) as err:
        world.run(runner)
    assert err.value.refused and runner.calls == []


def test_the_key_exclusion_does_not_refuse_a_private_store(world, monkeypatch, tmp_path):
    from lib import catalogue_key
    from lib import result_store

    monkeypatch.setenv(catalogue_key.EXCLUDE_ENV, "scripts/lib/target.py")
    monkeypatch.setenv(result_store.STORE_ENV, str(tmp_path / "private" / "results.sqlite"))
    cand = world.code_commit()
    world.run(FakeRunner({cand: (FAILED_A,), world.base: ()}))


def test_the_sandbox_is_removed_after_a_run(world):
    cand = world.code_commit()
    world.run(FakeRunner({cand: (FAILED_A,), world.base: ()}))
    assert list(world.sandbox.iterdir()) == []


def test_the_sandbox_is_removed_when_the_runner_raises(world):
    cand = world.code_commit()

    def boom(*args, **kwargs):
        raise RuntimeError("runner exploded")

    with pytest.raises(RuntimeError):
        world.run(boom)
    assert list(world.sandbox.iterdir()) == []


def test_remove_sandbox_only_touches_a_sandbox_directly_under_its_parent(tmp_path):
    inside = tmp_path / f"{gate.SANDBOX_PREFIX}abc"
    inside.mkdir()
    other = tmp_path / "keep"
    other.mkdir()
    gate.remove_sandbox(other, tmp_path)
    gate.remove_sandbox(inside, tmp_path / "elsewhere")
    assert other.exists() and inside.exists()
    gate.remove_sandbox(inside, tmp_path)
    assert not inside.exists()


def test_a_clean_candidate_run_writes_the_record_and_the_log_tail(world):
    cand = world.code_commit()
    big = "\n".join(f"line {i}" for i in range(1000))
    run = gate.SuiteRun(0, (), cand, log_tail=big)
    out = world.run(FakeRunner({cand: run}))
    stored = json.loads(out.record_path.read_text(encoding="utf-8"))
    assert stored["schema"] == gate.SCHEMA and stored["candidate_sha"] == cand and stored["base_sha"] == world.base
    lines = Path(stored["log"]).read_text(encoding="utf-8").splitlines()
    assert len(lines) == gate.LOG_TAIL_LINES and lines[-1] == "line 999"


def _costed_runner(failed_by_sha):
    """A runner that leaves a JUnit XML and a per-test report in the sandbox, as pytest would."""
    def runner(repo, sha, root, *, select, timeout_s):
        root = Path(root)
        (root / gate.JUNIT_NAME).write_text(f"<testsuites name='{sha}' rerun='{bool(select)}'/>",
                                            encoding="utf-8")
        (root / gate.REPORT_NAME).write_text(
            json.dumps({"kind": "collected", "nodeid": sha}) + "\n"
            + json.dumps({"kind": "report", "nodeid": sha, "when": "call", "outcome": "passed"}) + "\n",
            encoding="utf-8")
        ids = tuple(i for i in failed_by_sha[sha] if not select or i in select)
        return gate.SuiteRun(
            1 if ids else 0, ids, sha, cpu_s=12.34, peak_disk_mb=321, slot_wait_s=1.5, slots_held=4,
            slots_source="acquired", queued_at="2026-11-01T00:00:00.000Z",
            slots_acquired_at="2026-11-01T00:00:01.500Z", timeout_started_at="2026-11-01T00:00:01.600Z",
            pytest_argv=("cap-run.sh", "--", "pytest"), junit_path=str(root / gate.JUNIT_NAME),
            report_path=str(root / gate.REPORT_NAME))
    return runner


def test_the_record_carries_the_run_cost_and_keeps_its_junit_and_test_report(world):
    cand = world.code_commit()
    out = world.run(_costed_runner({cand: ()}))
    stored = json.loads(out.record_path.read_text(encoding="utf-8"))
    assert (stored["cpu_s"], stored["peak_disk_mb"], stored["slot_wait_s"], stored["slots_held"]) == (12.3, 321, 1.5, 4)
    assert stored["slots_source"] == "acquired" and stored["pytest_argv"] == ["cap-run.sh", "--", "pytest"]
    assert (stored["queued_at"], stored["slots_acquired_at"], stored["timeout_started_at"]) == (
        "2026-11-01T00:00:00.000Z", "2026-11-01T00:00:01.500Z", "2026-11-01T00:00:01.600Z")
    junit, report = Path(stored["junit_xml"]), Path(stored["tests_jsonl"])
    assert junit == out.record_path.with_suffix(".junit.xml") and cand in junit.read_text(encoding="utf-8")
    assert report == out.record_path.with_suffix(".tests.jsonl") and cand in report.read_text(encoding="utf-8")


def test_the_kept_files_are_the_candidate_runs_not_the_reruns(world):
    cand = world.code_commit()
    out = world.run(_costed_runner({cand: (FAILED_A,), world.base: ()}))
    assert out.record["status"] == gate.FAIL
    assert "rerun='False'" in Path(out.record["junit_xml"]).read_text(encoding="utf-8")
    baseline = gate.baseline_record(world.common, world.base)
    assert world.base in Path(baseline["junit_xml"]).read_text(encoding="utf-8") and baseline["cpu_s"] == 12.3


def test_a_run_without_files_records_empty_paths(world):
    cand = world.code_commit()
    out = world.run(FakeRunner({cand: ()}))
    assert (out.record["junit_xml"], out.record["tests_jsonl"], out.record["slots_held"]) == ("", "", 0)


def test_the_lock_serialises_concurrent_holders(tmp_path):
    path = tmp_path / "x.lock"
    got = threading.Event()

    def contender():
        with gate._exclusive(path):
            got.set()

    with gate._exclusive(path):
        thread = threading.Thread(target=contender)
        thread.start()
        time.sleep(0.3)
        assert not got.is_set()
    thread.join(5)
    assert got.is_set()


def test_waiter_sees_green_published_under_candidate_lock(world, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    cand = world.code_commit()
    runner = FakeRunner({cand: ()})
    entering = threading.Event()
    publish = threading.Event()
    writing = shared.write_record

    def paused(*args, **kwargs):
        entering.set()
        assert publish.wait(10)
        return writing(*args, **kwargs)

    monkeypatch.setattr(shared, "write_record", paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(world.run, runner, cand, reuse=True)
        assert entering.wait(10)
        second = pool.submit(world.run, runner, cand, reuse=True)
        try:
            import fcntl
            lock = shared.record_path(world.common, gate.RECORD_DIR, cand).with_suffix(".lock")
            with lock.open("a+") as stream, pytest.raises(BlockingIOError):
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            publish.set()
        assert first.result().record == second.result().record
    assert runner.shas() == [cand]
    world.run(runner, cand, reuse=False, reuse_results=False)
    assert runner.shas() == [cand, cand]


# ── admission: binding, status, waiver ────────────────────────────────────

def test_a_pass_record_bound_to_candidate_and_tip_is_admitted():
    assert gate.record_admits(make_record(SHA_A, SHA_B), SHA_A, SHA_B) == (True, gate.PASS)


def test_a_record_built_on_a_stale_tip_is_refused():
    ok, reason = gate.record_admits(make_record(SHA_A, SHA_B), SHA_A, "c" * 40)
    assert not ok and "remote tip" in reason


def test_a_record_for_another_candidate_is_refused_even_with_a_matching_sandbox():
    record = make_record(SHA_B, SHA_B, sandbox=SHA_A)
    ok, reason = gate.record_admits(record, SHA_A, SHA_B)
    assert not ok and "not" in reason


def test_a_record_stored_under_another_commits_name_is_refused(world):
    cand = world.code_commit()
    world.store(make_record(SHA_B, world.base, sandbox=cand), key=cand)
    decision = world.decide(cand)
    assert not decision.admitted and decision.kind == shared.REFUSED


def test_a_sandbox_built_from_another_commit_makes_a_record_unusable():
    ok, _ = gate.record_admits(make_record(SHA_A, SHA_B, sandbox=SHA_B), SHA_A, SHA_B)
    assert not ok


def test_a_record_of_another_schema_or_shape_is_refused():
    assert not gate.record_admits(["not", "a", "dict"], SHA_A, SHA_B)[0]
    assert not gate.record_admits({**make_record(SHA_A, SHA_B), "schema": "suite-run/v0"}, SHA_A, SHA_B)[0]
    assert not gate.record_admits({**make_record(SHA_A, SHA_B), "status": "MAYBE"}, SHA_A, SHA_B)[0]
    assert not gate.record_admits({**make_record(SHA_A, SHA_B), "new_failures": "x"}, SHA_A, SHA_B)[0]


def test_a_record_whose_status_contradicts_its_failure_lists_is_refused():
    assert not gate.record_admits(make_record(SHA_A, SHA_B, new=[FAILED_A]), SHA_A, SHA_B)[0]
    assert not gate.record_admits(make_record(SHA_A, SHA_B, reason="timeout"), SHA_A, SHA_B)[0]
    assert not gate.record_admits(make_record(SHA_A, SHA_B, status=gate.FAIL), SHA_A, SHA_B)[0]


def test_a_pass_is_read_only_from_a_command_that_finished_or_a_run_settled_by_reruns():
    assert gate.record_admits(make_record(SHA_A, SHA_B), SHA_A, SHA_B) == (True, gate.PASS)
    # tests the tip fails as well: the command exited 1, and no failure is new
    assert gate.record_admits(make_record(SHA_A, SHA_B, pytest_exit=1), SHA_A, SHA_B) == (True, gate.PASS)
    # a run cut short after collection: each id it left unfinished was rerun (``_rerun_detail``
    # says how) or fails on the tip as well; its exit is neither 0 nor 1
    settled = {"first_run": "unfinished", "failed_rounds": [], "result": "unconfirmed"}
    cut_short = make_record(SHA_A, SHA_B, pytest_exit=-9, unfinished=[FAILED_A, FAILED_B],
                            reruns={FAILED_A: settled}, baseline_failures=[FAILED_B])
    assert gate.record_admits(cut_short, SHA_A, SHA_B) == (True, gate.PASS)


@pytest.mark.parametrize("exit_code", [2, 5, None, "0", 1.0, True])
def test_a_pass_is_not_read_from_a_failed_or_cancelled_command(exit_code):
    ok, reason = gate.record_admits(make_record(SHA_A, SHA_B, pytest_exit=exit_code), SHA_A, SHA_B)
    assert not ok and f"exited {exit_code!r}" in reason


def test_a_pass_record_without_its_command_s_exit_is_refused():
    record = make_record(SHA_A, SHA_B)
    del record["pytest_exit"]
    ok, reason = gate.record_admits(record, SHA_A, SHA_B)
    assert not ok and "exited None" in reason


def test_a_cut_short_run_naming_no_unfinished_test_lends_a_pass_no_exit():
    for unfinished in ([], "", {}, 3, [None]):  # no id, no list, or a name that is no test id
        record = {**make_record(SHA_A, SHA_B, pytest_exit=-9), "unfinished": unfinished}
        ok, reason = gate.record_admits(record, SHA_A, SHA_B)
        assert not ok and "exited -9" in reason, unfinished


def test_a_cut_short_run_leaving_an_unfinished_test_unsettled_lends_a_pass_no_exit():
    rerun = {"first_run": "unfinished", "failed_rounds": [], "result": "unconfirmed"}
    for fields in ({}, {"reruns": {FAILED_B: rerun}}, {"reruns": {FAILED_A: {}}},
                   {"baseline_failures": [FAILED_B]}):
        record = make_record(SHA_A, SHA_B, pytest_exit=-9, unfinished=[FAILED_A], **fields)
        ok, reason = gate.record_admits(record, SHA_A, SHA_B)
        assert not ok and "exited -9" in reason, fields


def test_a_stored_pass_over_a_failed_command_makes_the_landing_run_the_suite_again(world):
    cand = world.code_commit()
    world.store(make_record(cand, world.base, pytest_exit=2))
    assert not world.decide(cand).admitted
    runner = FakeRunner({cand: ()})
    decision = gate.evaluate_landing(world.work, cand, world.base, runner=runner,
                                     sandbox_parent=str(world.sandbox))
    assert decision.admitted and runner.shas() == [cand]


def test_a_fail_record_is_refused_even_with_a_waiver_attached():
    record = make_record(SHA_A, SHA_B, status=gate.FAIL, new=[FAILED_A], waiver=WAIVER)
    ok, reason = gate.record_admits(record, SHA_A, SHA_B)
    assert not ok and "adds 1 test failure" in reason and FAILED_A in reason


def test_an_unavailable_record_needs_a_waiver_with_reason_and_time():
    record = make_record(SHA_A, SHA_B, status=gate.UNAVAILABLE, reason="pytest exited 2")
    assert not gate.record_admits(record, SHA_A, SHA_B)[0]
    for waiver in ({"reason": "", "at": NOW}, {"reason": "ok", "at": ""}, {"reason": "ok"}, "free text", 7):
        assert not gate.record_admits({**record, "waiver": waiver}, SHA_A, SHA_B)[0]
    ok, summary = gate.record_admits({**record, "waiver": WAIVER}, SHA_A, SHA_B)
    assert ok and "waived: pytest host offline" in summary


def test_a_waiver_is_attached_only_to_an_unavailable_run(world):
    cand = world.code_commit()
    failing = world.run(FakeRunner({cand: (FAILED_A,), world.base: ()}), waiver="trust me")
    assert failing.record["status"] == gate.FAIL and failing.record["waiver"] is None
    clean = world.run(FakeRunner({cand: ()}), waiver="trust me")
    assert clean.record["status"] == gate.PASS and clean.record["waiver"] is None
    hung = gate.SuiteRun(None, sandbox_core_sha=cand, timed_out=True)
    unavailable = world.run(FakeRunner({cand: hung}), waiver="host offline")
    assert unavailable.record["waiver"] == {"reason": "host offline", "at": NOW}
    assert unavailable.decision.admitted


def test_a_run_whose_sandbox_never_built_cannot_be_waived_into_a_landing(world):
    cand = world.code_commit()
    out = world.run(FakeRunner({cand: gate.SuiteRun(None, build_ok=False, detail="exit 3")}), waiver="host offline")
    assert out.record["status"] == gate.UNAVAILABLE and not out.decision.admitted


def test_an_unavailable_run_without_a_waiver_is_refused(world):
    cand = world.code_commit()
    out = world.run(FakeRunner({cand: gate.SuiteRun(None, sandbox_core_sha=cand, timed_out=True)}))
    assert not out.decision.admitted and "no waiver" in out.decision.reason


def test_waive_attaches_a_reason_to_an_unavailable_record_only(world):
    cand = world.code_commit()
    world.run(FakeRunner({cand: gate.SuiteRun(None, sandbox_core_sha=cand, timed_out=True)}))
    path, record = gate.waive_record(world.work, cand, "  host \n offline ", now=lambda: NOW)
    assert record["waiver"] == {"reason": "host offline", "at": NOW}
    assert world.decide(cand).admitted


def test_waive_refuses_a_fail_record_and_a_missing_one(world):
    cand = world.code_commit()
    with pytest.raises(shared.GateError, match="no suite record"):
        gate.waive_record(world.work, cand, "reason")
    world.run(FakeRunner({cand: (FAILED_A,), world.base: ()}))
    with pytest.raises(shared.GateError) as err:
        gate.waive_record(world.work, cand, "reason")
    assert err.value.refused and world.stored(cand)["waiver"] is None


def test_waive_refuses_an_empty_reason(world):
    cand = world.code_commit()
    world.run(FakeRunner({cand: gate.SuiteRun(None, sandbox_core_sha=cand, timed_out=True)}))
    with pytest.raises(shared.GateError):
        gate.waive_record(world.work, cand, "   ")


# ── landing decision, reuse, status ───────────────────────────────────────

def test_a_code_landing_without_a_record_is_refused_with_the_run_command(world):
    decision = world.decide(world.code_commit())
    assert not decision.admitted and gate.RUN_COMMAND in decision.line


def test_a_stored_pass_record_admits_and_a_remote_advance_stales_it(world):
    cand = world.code_commit()
    world.store(make_record(cand, world.base))
    assert world.decide(cand).admitted
    moved = world.advance_remote()
    stale = world.decide(cand, moved)
    assert not stale.admitted and "remote tip" in stale.line


def test_an_unreadable_record_is_a_refusal_not_a_crash(world):
    cand = world.code_commit()
    path = shared.record_path(world.common, gate.RECORD_DIR, cand)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    decision = world.decide(cand)
    assert not decision.admitted and "cannot decide" in decision.line


def test_the_decision_line_is_defused(world):
    cand = world.code_commit()
    world.store(make_record(cand, world.base, status=gate.UNAVAILABLE, reason="Permission denied by the sandbox"))
    line = world.decide(cand).line
    assert "REFUSED" in line and not PUSH_RIGHTS.search(line)


def test_cli_check_output_is_defused(world, capsys):
    cli = _cli()
    cand = world.code_commit()
    world.store(make_record(cand, world.base, status=gate.UNAVAILABLE, reason="Permission denied by the sandbox"))
    assert cli.main(["check", "-C", str(world.work), "--remote-sha", world.base]) == 1
    assert not PUSH_RIGHTS.search(capsys.readouterr().out)


def test_suite_status_is_the_decision_line(world):
    cand = world.code_commit()
    assert gate.suite_status(world.work, cand, world.base) == world.decide(cand).line


def test_evaluate_landing_reuses_an_admitting_record_without_running(world):
    cand = world.code_commit()
    world.store(make_record(cand, world.base))
    runner = FakeRunner({})
    decision = gate.evaluate_landing(world.work, cand, world.base, runner=runner)
    assert decision.admitted and runner.calls == []


def test_evaluate_landing_runs_when_the_stored_record_is_stale(world):
    cand = world.code_commit()
    world.store(make_record(cand, SHA_B))
    runner = FakeRunner({cand: ()})
    decision = gate.evaluate_landing(world.work, cand, world.base, runner=runner, sandbox_parent=str(world.sandbox))
    assert decision.admitted and runner.shas() == [cand]


def test_evaluate_landing_skips_the_run_for_an_exempt_landing(world):
    cand = world.docs_commit()
    runner = FakeRunner({})
    decision = gate.evaluate_landing(world.work, cand, world.base, runner=runner)
    assert decision.kind == gate.EXEMPT and runner.calls == []
    assert world.stored(cand) is None


def test_evaluate_landing_turns_a_git_error_into_a_refusal(world):
    decision = gate.evaluate_landing(world.work, SHA_A, world.base, runner=FakeRunner({}))
    assert not decision.admitted and "cannot decide" in decision.line


def test_admission_summary_names_the_waiver():
    record = make_record(SHA_A, SHA_B, status=gate.UNAVAILABLE, reason="timeout", waiver=WAIVER)
    assert "waived: pytest host offline" in gate.admission_summary(record)
    assert gate.admission_summary(make_record(SHA_A, SHA_B)) == gate.PASS


# ── pre-push hook ─────────────────────────────────────────────────────────

def test_pre_push_refuses_a_candidate_without_a_record(world):
    cand = world.code_commit()
    result = gate.prepush_decision([push_line(cand, world.base)], world.work)
    assert not result.allowed
    assert any(gate.RUN_COMMAND in m for m in result.messages)


def test_pre_push_admits_a_recorded_candidate(world):
    cand = world.code_commit()
    world.store(make_record(cand, world.base))
    result = gate.prepush_decision([push_line(cand, world.base)], world.work)
    assert result.allowed and gate.admission_line(cand) in result.messages


def test_the_admission_line_is_the_printed_form_even_for_a_sha_holding_403():
    cursed = "a" * 10 + "403" + "b" * 27
    line = gate.admission_line(cursed)
    assert PUSH_RIGHTS.search(line) is None and gate.defuse(line) == line


def test_pre_push_prints_the_waiver_in_effect(world):
    cand = world.code_commit()
    world.store(make_record(cand, world.base, status=gate.UNAVAILABLE, reason="timeout", waiver=WAIVER))
    result = gate.prepush_decision([push_line(cand, world.base)], world.work)
    assert result.allowed and any("waiver in effect" in m for m in result.messages)


def test_pre_push_refuses_a_record_built_on_an_older_tip(world):
    cand = world.code_commit()
    world.store(make_record(cand, world.base))
    moved = world.advance_remote()
    result = gate.prepush_decision([push_line(cand, moved)], world.work)
    assert not result.allowed


def test_pre_push_lets_a_docs_only_landing_through_and_names_the_files(world):
    cand = world.docs_commit()
    result = gate.prepush_decision([push_line(cand, world.base)], world.work)
    assert result.allowed
    text = "\n".join(result.messages)
    assert "exempt" in text and "docs/a.md" in text and "memory-global/m.md" in text


def test_pre_push_refuses_a_push_that_creates_the_trunk(world):
    cand = world.code_commit()
    assert not gate.prepush_decision([push_line(cand, ZEROS)], world.work).allowed


def test_pre_push_refuses_a_remote_tip_it_does_not_know(world):
    cand = world.code_commit()
    assert not gate.prepush_decision([push_line(cand, SHA_B)], world.work).allowed


def test_pre_push_ignores_pushes_to_other_branches(world):
    cand = world.code_commit()
    other = f"refs/heads/topic {cand} refs/heads/topic {ZEROS}"
    assert gate.prepush_decision([other], world.work).allowed


def test_pre_push_output_is_defused(world):
    cand = world.code_commit()
    world.store(make_record(cand, world.base, status=gate.UNAVAILABLE, reason="Permission denied"))
    result = gate.prepush_decision([push_line(cand, world.base)], world.work)
    assert not result.allowed and not any(PUSH_RIGHTS.search(m) for m in result.messages)


# ── process edge ──────────────────────────────────────────────────────────

def test_run_group_returns_output_and_exit_code():
    code, out, timed_out = gate.run_group([sys.executable, "-c", "print('hi'); raise SystemExit(3)"],
                                          cwd=None, env=dict(os.environ), timeout_s=30)
    assert (code, out.strip(), timed_out) == (3, "hi", False)


def test_run_group_terminates_the_group_on_timeout():
    started = time.monotonic()
    _, _, timed_out = gate.run_group([sys.executable, "-c", "import time; time.sleep(60)"],
                                     cwd=None, env=dict(os.environ), timeout_s=0.5, grace_s=5)
    assert timed_out and time.monotonic() - started < 20


def test_run_group_escalates_to_kill_when_term_is_ignored():
    code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); time.sleep(60)"
    started = time.monotonic()
    rc, out, timed_out = gate.run_group([sys.executable, "-c", code], cwd=None, env=dict(os.environ),
                                        timeout_s=1.0, grace_s=0.5)
    assert timed_out and rc == -signal.SIGKILL and time.monotonic() - started < 20


RUN_GROUP_UNDER_SIGTERM = """\
import os, sys
sys.path.insert(0, {scripts!r})
from lib import suite_gate as gate
gate.run_group(["sh", "-c", "sleep 300 & echo $! > " + {pidfile!r} + "; wait"], cwd=None,
               env=dict(os.environ), timeout_s=600, grace_s=2)
"""


def test_run_group_kills_the_whole_group_when_the_gate_gets_sigterm(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    proc = subprocess.Popen([sys.executable, "-c", RUN_GROUP_UNDER_SIGTERM.format(
        scripts=str(SCRIPTS_DIR), pidfile=str(pidfile))])
    try:
        deadline = time.monotonic() + 30
        while not (pidfile.exists() and pidfile.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        grandchild = int(pidfile.read_text())
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=30) == 128 + signal.SIGTERM
        deadline = time.monotonic() + 10
        alive = True
        while alive and time.monotonic() < deadline:
            try:
                os.kill(grandchild, 0)
                time.sleep(0.05)
            except ProcessLookupError:
                alive = False
        assert not alive
    finally:
        proc.kill()


def test_run_group_reports_a_missing_binary_as_a_gate_error(tmp_path):
    with pytest.raises(shared.GateError):
        gate.run_group([str(tmp_path / "nope")], cwd=None, env=dict(os.environ), timeout_s=5)


def test_the_sandbox_scrub_list_is_read_from_the_sandbox_script():
    names = gate.sandbox_scrub_names(SCRIPTS_DIR / gate.SANDBOX_SCRIPT)
    assert names and all(re.fullmatch(r"[A-Z][A-Z0-9_]+", n) for n in names)


def test_a_sandbox_script_without_a_scrub_list_is_an_error(tmp_path):
    script = tmp_path / "isb.sh"
    script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    with pytest.raises(shared.GateError):
        gate.sandbox_scrub_names(script)


def _suite_env(base, scrub=("SECRET_TOKEN",)):
    return gate.suite_env(Path("/sb"), "/real/userbase", Path("/sb/failures.txt"), scrub, base_env=base)


def test_suite_env_drops_scrubbed_agent_and_pytest_names():
    env = _suite_env({"PATH": "/opt/kept", "SECRET_TOKEN": "s", "AGENTCTL_SESSION": "x", "PYTEST_ADDOPTS": "-n 8",
                      "PYTHONPATH": "/evil", "KEEP": "1"})
    assert env["KEEP"] == "1" and env["PATH"] == "/opt/kept"
    for gone in ("SECRET_TOKEN", "AGENTCTL_SESSION", "PYTEST_ADDOPTS"):
        assert gone not in env
    assert env["PYTHONPATH"] == "/sb/plugin"


def test_suite_env_roots_every_home_in_the_sandbox():
    env = _suite_env({})
    assert env["HOME"] == "/sb/home" and env["CLAUDE_AGENT_HOME"] == "/sb/home/.claude-agent"
    assert env["CLAUDE_CONFIG_DIR"] == "/sb/home/.claude-agent" and env["CLAUDE_INSTRUCTIONS_REPO"] == "/sb/core"
    assert env["TMPDIR"] == "/sb/tmp" and env[gate.FAILURES_ENV] == "/sb/failures.txt"


def test_suite_env_never_passes_the_agent_session_on():
    env = _suite_env({"AGENTCTL_SESSION": "abc", "AGENTCTL_NODE": "n", "PYTEST_ADDOPTS": "-x"})
    assert not [n for n in env if n.startswith("AGENTCTL_")] and "PYTEST_ADDOPTS" not in env


def test_suite_env_keeps_the_real_user_site():
    assert _suite_env({})["PYTHONUSERBASE"] == "/real/userbase"


def test_suite_env_gives_git_a_fixed_identity():
    env = _suite_env({"GIT_AUTHOR_NAME": "someone else"})
    assert env["GIT_AUTHOR_NAME"] == "suite-gate" and env["GIT_COMMITTER_EMAIL"] == "suite-gate@localhost"


def test_pytest_argv_runs_the_whole_tree_or_exactly_the_selected_ids(tmp_path):
    root = tmp_path / "linked-tmp"
    sandbox = tmp_path / "sandbox"
    (sandbox / "core").mkdir(parents=True)
    root.symlink_to(sandbox, target_is_directory=True)
    whole = gate.pytest_argv(root, (), 100)
    assert "scripts/tests" in whole and "--continue-on-collection-errors" in whole
    # pytest collects from the physical cwd. A symlink in --rootdir strips the
    # file path from selected node IDs and merges fixture scopes across modules.
    assert whole[whole.index("--rootdir") + 1] == str(sandbox.resolve() / "core")
    assert gate.PLUGIN_MODULE in whole
    assert whole[whole.index("--timeout") + 1] == str(100 + gate.KILL_GRACE_S + gate.CAP_RUN_SLACK_S)
    picked = gate.pytest_argv(root, (FAILED_A, FAILED_B), 100)
    assert FAILED_A in picked and FAILED_B in picked and "scripts/tests" not in picked
    assert "--extra-tasks" not in whole
    widened = gate.pytest_argv(root, (), 100, extra_tasks=1024)
    assert widened[1:3] == ["--extra-tasks", "1024"] and widened.index("--") > widened.index("--timeout")


def test_a_slot_holder_gets_cap_run_headroom_for_every_slot_holder_the_limiter_admits_at_once(tmp_path):
    from lib import test_slots

    assert gate.slot_holder_extra_tasks(test_slots.Limits(8, 4, tmp_path), 100) == 200
    assert gate.slot_holder_extra_tasks(test_slots.Limits(8, 3, tmp_path), 100) == 300, "a partial share counts"
    assert gate.slot_holder_extra_tasks(test_slots.Limits(8, 8, tmp_path), 100) == 100
    assert gate.slot_holder_extra_tasks(test_slots.Limits(4, 8, tmp_path), 100) == 100


def test_the_per_run_headroom_is_read_from_config_like_the_timeout(tmp_path):
    config = tmp_path / "config.md"
    config.write_text("| `fanout-cap-extra-tasks` | `300` |\n", encoding="utf-8")
    assert gate.configured_extra_tasks(config) == 300
    config.write_text("| `fanout-cap-extra-tasks` | `many` |\n", encoding="utf-8")
    assert gate.configured_extra_tasks(config) == gate.CAP_RUN_EXTRA_TASKS
    from agentctl.config import parse_config_md
    assert int(parse_config_md(None)["fanout-cap-extra-tasks"]) == gate.CAP_RUN_EXTRA_TASKS == 512, \
        "config.md row equals the constant"


def test_cap_run_default_headroom_equals_the_config_row(tmp_path):
    from agentctl.config import parse_config_md
    stub = tmp_path / "ps"
    stub.write_text("#!/bin/sh\necho 1000\n", encoding="utf-8")
    stub.chmod(0o755)
    recorded = tmp_path / "cap"
    bash_env = tmp_path / "bash_env"
    bash_env.write_text(
        'ulimit() { case "$1" in -u) echo "$2" > "$CAP_RECORD" ;; *) echo unlimited ;; esac; }\n',
        encoding="utf-8")
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "BASH_ENV": str(bash_env), "CAP_RECORD": str(recorded)}
    cap_run = Path(__file__).resolve().parents[1] / "cap-run.sh"
    proc = subprocess.run(["bash", str(cap_run), "--", "true"], capture_output=True, text=True, env=env)
    assert proc.returncode == 0, proc.stderr
    assert int(recorded.read_text()) == 1000 + int(parse_config_md(None)["fanout-cap-extra-tasks"])


def _fake_group(failed=(FAILED_A,), build_rc=0, pytest_rc=1, timed_out=False):
    calls = []

    def fake(argv, *, cwd, env, timeout_s, grace_s=gate.KILL_GRACE_S, pass_fds=()):
        calls.append((list(argv), cwd, env, timeout_s))
        if Path(argv[0]).name == gate.SANDBOX_SCRIPT:
            if build_rc == 0:
                root = Path(argv[argv.index("--root") + 1])
                core = root / "core"
                core.mkdir(parents=True)
                subprocess.run(["git", "init", "-q", str(core)], check=True)
                subprocess.run(["git", "-C", str(core), "-c", "user.name=t", "-c", "user.email=t@e.invalid",
                                "commit", "-q", "--allow-empty", "-m", "i"], check=True)
                (root / "sandbox.env").write_text("ISB_CORE_SHA=x\n", encoding="utf-8")
            return build_rc, "build output", False
        Path(env[gate.FAILURES_ENV]).write_text("".join(f"{f}\n" for f in failed), encoding="utf-8")
        return pytest_rc, "p1\np2\n", timed_out

    fake.calls = calls
    return fake


def test_default_runner_builds_the_sandbox_then_runs_pytest_in_it(tmp_path, monkeypatch):
    fake = _fake_group()
    monkeypatch.setattr(gate, "run_group", fake)
    root = tmp_path / "root"
    root.mkdir()
    run = gate.default_runner(tmp_path, SHA_A, root, select=(), timeout_s=50)
    core_sha = subprocess.run(["git", "-C", str(root / "core"), "rev-parse", "HEAD"], capture_output=True,
                              text=True).stdout.strip()
    assert (run.pytest_exit, run.failures, run.sandbox_core_sha) == (1, (FAILED_A,), core_sha)
    build, pytest_call = fake.calls
    assert build[0][build[0].index("--core-ref") + 1] == SHA_A and build[3] == gate.BUILD_TIMEOUT_S
    assert pytest_call[1] == root / "core" and pytest_call[3] == 50
    assert (root / "plugin" / f"{gate.PLUGIN_MODULE}.py").read_text(encoding="utf-8") == gate.PLUGIN_SOURCE


def test_default_runner_reuses_an_existing_sandbox_for_a_rerun(tmp_path, monkeypatch):
    fake = _fake_group()
    monkeypatch.setattr(gate, "run_group", fake)
    root = tmp_path / "root"
    root.mkdir()
    gate.default_runner(tmp_path, SHA_A, root, select=(), timeout_s=50)
    gate.default_runner(tmp_path, SHA_A, root, select=(FAILED_A,), timeout_s=50)
    builds = [c for c in fake.calls if Path(c[0][0]).name == gate.SANDBOX_SCRIPT]
    assert len(builds) == 1 and FAILED_A in fake.calls[-1][0]
    assert "--extra-tasks" not in fake.calls[-1][0], "a rerun holds no slots and keeps cap-run's headroom"


def test_default_runner_reports_a_failed_build(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "run_group", _fake_group(build_rc=3))
    root = tmp_path / "root"
    root.mkdir()
    run = gate.default_runner(tmp_path, SHA_A, root, select=(), timeout_s=50)
    assert not run.build_ok and "exit 3" in run.detail
    assert gate.classify(run, SHA_A)[1].startswith("sandbox build failed")


def test_default_runner_reports_a_timed_out_pytest(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "run_group", _fake_group(timed_out=True))
    root = tmp_path / "root"
    root.mkdir()
    run = gate.default_runner(tmp_path, SHA_A, root, select=(), timeout_s=50)
    assert run.timed_out and run.pytest_exit is None


# ── the runner's worker slots and run cost ────────────────────────────────

def _slot_dir():
    from lib import test_slots

    return test_slots.configured().directory


def _holding_fake(seen):
    """A fake run_group that notes, while 'pytest' runs, the env it got and the slots then held."""
    from lib import test_slots

    inner = _fake_group(failed=())

    def fake(argv, *, cwd, env, timeout_s, grace_s=gate.KILL_GRACE_S, pass_fds=()):
        if Path(argv[0]).name != gate.SANDBOX_SCRIPT:
            seen.append({"at": time.time(), "env": dict(env), "timeout_s": timeout_s,
                         "held": test_slots.held(_slot_dir()),
                         "passed": sorted(test_slots._file_key(os.fstat(fd)) for fd in pass_fds)})
        return inner(argv, cwd=cwd, env=env, timeout_s=timeout_s, grace_s=grace_s)

    return fake


def test_a_full_run_holds_its_slots_while_pytest_runs_and_tells_pytest_how_many(tmp_path, monkeypatch):
    from lib import test_slots

    seen = []
    monkeypatch.setattr(gate, "run_group", _holding_fake(seen))
    root = tmp_path / "root"
    root.mkdir()
    run = gate.default_runner(tmp_path, SHA_A, root, select=(), timeout_s=50)
    want = test_slots.configured().per_run
    (during,) = seen
    assert len(during["held"]) == want and {pid for _, pid in during["held"]} == {os.getpid()}
    held_keys = sorted(test_slots._file_key(os.stat(_slot_dir() / slot)) for slot, _ in during["held"])
    assert during["passed"] == held_keys, "pytest gets the slot descriptors, so it keeps them if the gate dies"
    assert during["env"][gate.XDIST_WORKERS_ENV] == during["env"][test_slots.HELD_ENV] == str(want)
    assert during["env"][gate.REPORT_ENV] == str(root / gate.REPORT_NAME)
    assert (run.slots_held, run.slots_source) == (want, test_slots.ACQUIRED)
    assert test_slots.held(_slot_dir()) == [], "the slots are released when pytest ends"
    assert run.pytest_argv[run.pytest_argv.index("--junitxml") + 1] == str(root / gate.JUNIT_NAME)
    assert run.pytest_argv[run.pytest_argv.index("--extra-tasks") + 1] == str(
        gate.slot_holder_extra_tasks(test_slots.configured()))
    assert run.queued_at <= run.slots_acquired_at <= run.timeout_started_at


def test_the_timeout_starts_after_the_wait_for_slots(tmp_path, monkeypatch):
    from lib import test_slots

    limits = test_slots.configured()
    blockers = [test_slots.acquire(limits.per_run, limits=limits) for _ in range(limits.total // limits.per_run)]
    assert 0 <= limits.total - len(test_slots.held(limits.directory)) < limits.per_run
    freed = []

    def free_later():
        time.sleep(1.0)
        freed.append(time.time())
        for blocker in blockers:
            blocker.release()

    seen = []
    monkeypatch.setattr(gate, "run_group", _holding_fake(seen))
    root = tmp_path / "root"
    root.mkdir()
    threading.Thread(target=free_later, daemon=True).start()
    run = gate.default_runner(tmp_path, SHA_A, root, select=(), timeout_s=50)
    assert run.slot_wait_s > 0 and seen[0]["at"] >= freed[0]
    assert run.slots_acquired_at >= gate.iso_instant(freed[0]), "slots came only once the blockers let go"
    assert seen[0]["timeout_s"] == 50, "the whole timeout is left after the wait"
    assert run.slots_acquired_at <= run.timeout_started_at and run.queued_at < run.slots_acquired_at


def test_a_run_that_waits_past_the_slot_limit_is_unavailable_and_names_the_holders(tmp_path, monkeypatch):
    from lib import test_slots

    real = test_slots.configured()
    limits = test_slots.Limits(real.total, real.per_run, real.directory, max_wait_s=1)
    monkeypatch.setattr(gate.test_slots, "configured", lambda *a, **k: limits)
    blockers = [test_slots.acquire(limits.per_run, limits=limits) for _ in range(limits.total // limits.per_run)]
    seen = []
    monkeypatch.setattr(gate, "run_group", _holding_fake(seen))
    root = tmp_path / "root"
    root.mkdir()
    try:
        run = gate.default_runner(tmp_path, SHA_A, root, select=(), timeout_s=50)
    finally:
        for blocker in blockers:
            blocker.release()
    assert seen == [], "pytest never started"
    ids, reason = gate.classify(run, run.sandbox_core_sha)
    assert ids == () and reason.startswith("no test slots came free within 1 s") and f"pid {os.getpid()}" in reason
    assert gate.derive_status([], reason) == gate.UNAVAILABLE and run.slot_wait_s >= 1.0


def test_a_serial_rerun_takes_no_slot(tmp_path, monkeypatch):
    from lib import test_slots

    limits = test_slots.configured()
    blockers = [test_slots.acquire(limits.per_run, limits=limits) for _ in range(limits.total // limits.per_run)]
    seen = []
    monkeypatch.setattr(gate, "run_group", _holding_fake(seen))
    root = tmp_path / "root"
    root.mkdir()
    try:
        run = gate.default_runner(tmp_path, SHA_A, root, select=(FAILED_A,), timeout_s=50)
    finally:
        for blocker in blockers:
            blocker.release()
    assert (run.slots_held, run.slot_wait_s, run.queued_at) == (0, 0.0, "")
    assert test_slots.HELD_ENV not in seen[0]["env"] and gate.XDIST_WORKERS_ENV not in seen[0]["env"]


def test_a_run_inside_a_slotted_run_takes_no_more(tmp_path, monkeypatch):
    from lib import test_slots

    monkeypatch.setenv(test_slots.HELD_ENV, "3")
    seen = []
    monkeypatch.setattr(gate, "run_group", _holding_fake(seen))
    root = tmp_path / "root"
    root.mkdir()
    run = gate.default_runner(tmp_path, SHA_A, root, select=(), timeout_s=50)
    assert (run.slots_held, run.slots_source) == (3, test_slots.INHERITED) and seen[0]["held"] == []


def test_the_disk_peak_samples_at_start_periodically_and_at_stop(tmp_path):
    sizes = iter([5, 9, 7, 7, 7, 7, 7, 7, 7, 7, 7, 3])
    with gate.DiskPeak(tmp_path, interval_s=0.01, measure=lambda _: next(sizes, 2)) as disk:
        time.sleep(0.2)
    assert disk.peak_mb == 9


def test_du_measures_a_directory(tmp_path):
    (tmp_path / "blob").write_bytes(b"x" * (3 * 1024 * 1024))
    assert gate.disk_mb(tmp_path) >= 3 and gate.disk_mb(tmp_path / "missing") is None


def test_disk_peak_uses_one_stop_budget_and_keeps_the_last_success(monkeypatch, tmp_path):
    entered, finish = threading.Event(), threading.Event()
    budgets = []

    def scan(path, *, timeout_s):
        budgets.append(timeout_s)
        if len(budgets) == 1:
            return 7
        entered.set()
        finish.wait(10)
        return None

    monkeypatch.setattr(gate, "disk_mb", scan)
    monkeypatch.setattr(gate, "DISK_BUDGET_S", 0.15)
    disk = gate.DiskPeak(tmp_path, interval_s=0.01)
    try:
        with disk:
            assert entered.wait(5)
        assert disk.incomplete and disk.peak_mb == 7
        assert not finish.is_set() and disk._thread.is_alive()
    finally:
        finish.set()
        disk._thread.join(5)
    assert not disk._thread.is_alive() and budgets == [0.15, 0.15]


def test_disk_peak_reaps_a_slow_final_du_and_preserves_a_successful_verdict(monkeypatch, tmp_path):
    du = tmp_path / "du"
    pid = tmp_path / "pid"
    du.write_text("#!/bin/sh\necho 12\n")
    du.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(gate, "DISK_BUDGET_S", 0.5)
    with gate.DiskPeak(tmp_path, interval_s=3600) as disk:
        du.write_text('#!/bin/sh\necho $$ > "$2/pid"\nexec /bin/sleep 30\n')
    disk._thread.join(5)
    assert not disk._thread.is_alive() and disk.incomplete
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    run = gate.SuiteRun(0, (), SHA_A, peak_disk_mb=disk.peak_mb, disk_sample_incomplete=disk.incomplete)
    assert gate.cost_fields(run)["disk_sample_incomplete"] and gate.cost_fields(run)["peak_disk_mb"] == 12
    assert gate.observe(run, SHA_A) == gate.Observation()


def test_partial_or_missing_du_does_not_supply_a_peak(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with gate.DiskPeak(tmp_path, interval_s=3600) as disk:
        du = tmp_path / "du"
        du.write_text("#!/bin/sh\necho 111\nexit 1\n")
        du.chmod(0o700)
    assert disk.incomplete and disk.peak_mb is None


def test_iso_instant_keeps_milliseconds():
    assert gate.iso_instant(1762992000.25) == "2025-11-13T00:00:00.250Z"


# ── the recording plugin, on a real two-file project ──────────────────────

def _plugin_project(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (project / "test_red.py").write_text("def test_red():\n    assert False\n", encoding="utf-8")
    (project / "test_broken.py").write_text("import module_that_does_not_exist\n", encoding="utf-8")
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / f"{gate.PLUGIN_MODULE}.py").write_text(gate.PLUGIN_SOURCE, encoding="utf-8")
    return project, plugin


def _plugin_run(tmp_path, *extra):
    project, plugin = _plugin_project(tmp_path)
    out = tmp_path / "failures.txt"
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("AGENTCTL_", "SUITE_GATE", "PYTEST_")) and k != "PYTHONPATH"}
    env.update(PYTHONPATH=str(plugin), **{gate.FAILURES_ENV: str(out)})
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", str(project), "-q", "--continue-on-collection-errors", "--rootdir", str(project),
         "-p", gate.PLUGIN_MODULE, "-p", "no:cacheprovider", *extra],
        cwd=project, env=env, capture_output=True, text=True,
    )
    return proc, gate.read_failures(out)


def test_the_plugin_records_failed_tests_and_collection_errors(tmp_path):
    proc, failures = _plugin_run(tmp_path, "-p", "no:xdist")
    assert proc.returncode == 1
    assert failures == ("test_broken.py", "test_red.py::test_red")


@pytest.mark.skipif(importlib.util.find_spec("xdist") is None, reason="pytest-xdist is not installed")
def test_the_plugin_records_the_same_failures_under_xdist(tmp_path):
    proc, failures = _plugin_run(tmp_path, "-n", "2")
    assert proc.returncode == 1
    assert failures == ("test_broken.py", "test_red.py::test_red")


def test_the_plugin_stays_silent_without_its_environment_variable(tmp_path):
    project, plugin = _plugin_project(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SUITE_GATE", "PYTEST_")) and k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(plugin)
    proc = subprocess.run([sys.executable, "-m", "pytest", str(project / "test_ok.py"), "-q", "--rootdir", str(project),
                           "-p", gate.PLUGIN_MODULE, "-p", "no:cacheprovider"],
                          cwd=project, env=env, capture_output=True, text=True)
    assert proc.returncode == 0 and not list(tmp_path.glob("*.txt"))


def test_read_failures_of_a_missing_file_is_empty(tmp_path):
    assert gate.read_failures(tmp_path / "none.txt") == ()


# ── configuration ─────────────────────────────────────────────────────────

def test_the_default_timeout_equals_the_config_row():
    assert gate.configured_timeout_s() == gate.DEFAULT_TIMEOUT_S == 7200
    row = re.search(r"^\| `suite-gate-timeout-s` \| `(\d+)` \|", (REPO_DIR / "config.md").read_text(encoding="utf-8"), re.M)
    assert row and int(row.group(1)) == gate.DEFAULT_TIMEOUT_S


def test_the_config_row_has_a_rationale_row():
    text = (REPO_DIR / "docs" / "operations" / "config-rationale.md").read_text(encoding="utf-8")
    assert re.search(r"^\| `suite-gate-timeout-s` \| `7200` \|", text, re.M)


@pytest.mark.parametrize("value,expected", [("120", 120), ("abc", gate.DEFAULT_TIMEOUT_S), ("0", gate.DEFAULT_TIMEOUT_S), ("-5", gate.DEFAULT_TIMEOUT_S), ("", gate.DEFAULT_TIMEOUT_S)])
def test_the_configured_timeout_falls_back_on_a_bad_row(tmp_path, value, expected):
    config = tmp_path / "config.md"
    config.write_text(f"| `{gate.CONFIG_KEY}` | `{value or ' '}` | meaning |\n", encoding="utf-8")
    assert gate.configured_timeout_s(config) == expected


def test_a_config_without_the_row_falls_back(tmp_path):
    config = tmp_path / "config.md"
    config.write_text("| `other-key` | `5` | meaning |\n", encoding="utf-8")
    assert gate.configured_timeout_s(config) == gate.DEFAULT_TIMEOUT_S


def test_the_plugin_reads_the_env_var_the_runner_sets():
    assert f'os.environ.get("{gate.FAILURES_ENV}")' in gate.PLUGIN_SOURCE


def _execution(failed_rounds=(frozenset({FAILED_A}), frozenset({FAILED_A})), **over):
    first = gate.PartialSet("c" * 40, "b" * 40, frozenset({FAILED_A, "t::ok"}), frozenset({"t::ok"}))
    fields = dict(root=Path("/sb"), candidate_run=None, candidate_ids=(FAILED_A,), unfinished=(), reason="",
                  baseline={"status": gate.COMPLETE, "failures": []}, baseline_cache="built",
                  first=first, new=(FAILED_A,), reruns=gate.Reruns(tuple(failed_rounds)), rerun_tip="b" * 40,
                  kept={})
    return gate.Execution(**{**fields, **over})


def test_judge_counts_a_confirmed_new_failure():
    verdict = gate._judge(_execution())
    assert verdict.new_failures == (FAILED_A,) and verdict.reason == "" and verdict.baseline_cache == "built"


def test_judge_lets_an_unconfirmed_failure_pass():
    verdict = gate._judge(_execution(failed_rounds=(frozenset(), frozenset())))
    assert verdict.new_failures == () and verdict.unconfirmed == (FAILED_A,) and verdict.reason == ""


def test_judge_confirms_a_failure_of_the_second_rerun_alone():
    verdict = gate._judge(_execution(failed_rounds=(frozenset(), frozenset({FAILED_A}))))
    assert verdict.new_failures == (FAILED_A,) and verdict.unconfirmed == ()


def test_judge_reports_an_unavailable_baseline():
    baseline = {"status": gate.UNAVAILABLE, "unavailable_reason": "pytest exited 4", "failures": []}
    verdict = gate._judge(_execution(baseline=baseline, new=(), reruns=None, first=None))
    assert "the tip's baseline is unavailable: pytest exited 4" in verdict.reason and verdict.new_failures == ()


def test_judge_keeps_the_candidate_runs_own_unavailable_reason():
    verdict = gate._judge(_execution(reason="pytest exited 4", baseline=None, baseline_cache="none",
                                     new=(), reruns=None, first=None))
    assert verdict.reason == "pytest exited 4" and verdict.baseline_failures == ()


# ── command line ──────────────────────────────────────────────────────────

def _cli():
    spec = importlib.util.spec_from_file_location("suite_gate_cli", CLI_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_run_admits_a_clean_candidate_and_ends_with_the_record(world, capsys):
    cli = _cli()
    cand = world.code_commit()
    seams = dict(runner=FakeRunner({cand: ()}), sandbox_parent=str(world.sandbox))
    assert cli.main(["run", "-C", str(world.work), "--remote-sha", world.base], **seams) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("SUITE: ADMITTED") for line in lines)
    assert lines[-1] == f"RECORD: {shared.record_path(world.common, gate.RECORD_DIR, cand)}"


@pytest.mark.parametrize("kind", ["concurrent", "serial", "touch", "cold", "waived", "other_base", "unhidden"])
def test_only_concurrent_ordinary_requests_share_a_new_bound_pass(world, monkeypatch, kind):
    from contextlib import contextmanager

    monkeypatch.delenv(gate.result_store.STORE_ENV, raising=False)
    monkeypatch.delenv(gate.EXTRA_PYTHONPATH_ENV, raising=False)
    candidate = world.code_commit()
    stored = dict(make_record(candidate, world.base), hermetic=True,
                  candidate_failures=[], baseline_failures=[], baseline_cache="none",
                  unconfirmed=[], log="", duration_s=1, build_s=1)
    if kind == "waived":
        stored.update(status=gate.UNAVAILABLE, waiver=WAIVER, unavailable_reason="lost")
    if kind == "other_base":
        stored["base_sha"] = SHA_A
    if kind == "unhidden":
        stored["hermetic"] = False
    if kind in ("serial", "touch"):
        world.store(stored)
    lock = gate.candidate_lock

    @contextmanager
    def published(common, sha):
        with lock(common, sha):
            if kind == "touch":
                shared.record_path(common, gate.RECORD_DIR, sha).touch()
            elif kind != "serial":
                world.store(stored)
            yield

    monkeypatch.setattr(gate, "candidate_lock", published)
    runner = FakeRunner({candidate: ()})
    args = ["run", "-C", str(world.work), "--remote-sha", world.base]
    if kind == "cold":
        args.append("--no-reuse")
    assert _cli().main(args, runner=runner, sandbox_parent=str(world.sandbox)) == 0
    assert runner.shas() == ([] if kind == "concurrent" else [candidate])


def test_cli_run_refuses_a_new_failure_and_names_it(world, capsys):
    cli = _cli()
    cand = world.code_commit()
    seams = dict(runner=FakeRunner({cand: (FAILED_A,), world.base: ()}), sandbox_parent=str(world.sandbox))
    assert cli.main(["run", "-C", str(world.work), "--remote-sha", world.base], **seams) == 1
    out = capsys.readouterr().out
    assert f"NEW FAILURE {FAILED_A}" in out and "SUITE: REFUSED" in out


def test_cli_run_on_a_docs_only_landing_is_exempt_and_writes_no_record(world, capsys):
    cli = _cli()
    world.docs_commit()
    runner = FakeRunner({})
    assert cli.main(["run", "-C", str(world.work), "--remote-sha", world.base], runner=runner) == 0
    out = capsys.readouterr().out
    assert "SUITE: exempt" in out and "docs/a.md" in out and "RECORD:" not in out
    assert runner.calls == []


def test_cli_run_on_a_non_descendant_exits_refused(world, capsys):
    cli = _cli()
    world.code_commit()
    tip = world.advance_remote()
    runner = FakeRunner({})
    assert cli.main(["run", "-C", str(world.work), "--remote-sha", tip], runner=runner) == 1
    assert runner.calls == []


def test_cli_check_reads_the_record_and_never_runs(world, capsys):
    cli = _cli()
    cand = world.code_commit()
    runner = FakeRunner({})
    args = ["check", "-C", str(world.work), "--remote-sha", world.base]
    assert cli.main(args, runner=runner) == 1
    world.store(make_record(cand, world.base))
    assert cli.main(args, runner=runner) == 0
    assert "SUITE: ADMITTED" in capsys.readouterr().out
    assert runner.calls == []


def test_cli_run_stamps_the_record_with_the_injected_clock(world):
    cli = _cli()
    cand = world.code_commit()
    seams = dict(runner=FakeRunner({cand: ()}), sandbox_parent=str(world.sandbox), clock=lambda: "2026-01-02T03:04:05Z")
    assert cli.main(["run", "-C", str(world.work), "--remote-sha", world.base], **seams) == 0
    assert world.stored(cand)["ran_at"] == "2026-01-02T03:04:05Z"


def test_cli_check_evaluates_an_explicit_record_file(world, tmp_path, capsys):
    cli = _cli()
    cand = world.code_commit()
    elsewhere = tmp_path / "rec.json"
    elsewhere.write_text(json.dumps(make_record(cand, world.base)), encoding="utf-8")
    assert cli.main(["check", "-C", str(world.work), "--remote-sha", world.base, "--record", str(elsewhere)]) == 0


def test_cli_show_prints_the_stored_status_and_is_read_only(world, capsys):
    cli = _cli()
    cand = world.code_commit()
    assert cli.main(["show", "-C", str(world.work)]) == 0
    assert "no record" in capsys.readouterr().out
    world.store(make_record(cand, world.base))
    assert cli.main(["show", "-C", str(world.work)]) == 0
    assert "PASS" in capsys.readouterr().out


def test_cli_waive_covers_unavailable_only(world, capsys):
    cli = _cli()
    cand = world.code_commit()
    world.store(make_record(cand, world.base, status=gate.FAIL, new=[FAILED_A]))
    assert cli.main(["waive", "-C", str(world.work), "--sha", cand, "--reason", "because"]) == 1
    world.store(make_record(cand, world.base, status=gate.UNAVAILABLE, reason="timeout"))
    assert cli.main(["waive", "-C", str(world.work), "--sha", cand, "--reason", "because"]) == 0
    assert cli.main(["check", "-C", str(world.work), "--remote-sha", world.base]) == 0


def test_cli_missing_repository_is_a_usage_or_environment_error(tmp_path, monkeypatch, capsys):
    cli = _cli()
    assert cli.main(["check", "-C", str(tmp_path / "nope"), "--remote-sha", "HEAD"]) == 2
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert cli.main(["check", "-C", str(outside), "--remote-sha", "HEAD"]) == 2
    out = capsys.readouterr().out
    assert "not inside a repository checkout" in out and "-C" in out


def test_cli_check_started_in_a_subdirectory_still_reads_the_gate(world, monkeypatch, capsys):
    cli = _cli()
    cand = world.code_commit()
    inside = world.work / "scripts"
    assert cli.main(["check", "-C", str(inside), "--sha", cand, "--remote-sha", world.base]) == 1
    assert "REFUSED" in capsys.readouterr().out
    monkeypatch.chdir(inside)
    assert cli.main(["check", "--sha", cand, "--remote-sha", world.base]) == 1
    assert "REFUSED" in capsys.readouterr().out
    world.store(make_record(cand, world.base))
    assert cli.main(["check", "--sha", cand, "--remote-sha", world.base]) == 0


def test_cli_pre_push_exit_codes(world, monkeypatch, capsys):
    cli = _cli()
    cand = world.code_commit()
    monkeypatch.chdir(world.work)
    monkeypatch.setattr(sys, "stdin", io.StringIO(push_line(cand, world.base) + "\n"))
    assert cli.main(["pre-push", "origin", "url"]) == 1
    assert gate.RUN_COMMAND in capsys.readouterr().err
    world.store(make_record(cand, world.base))
    monkeypatch.setattr(sys, "stdin", io.StringIO(push_line(cand, world.base) + "\n"))
    assert cli.main(["pre-push", "origin", "url"]) == 0


def test_cli_pre_push_refuses_when_the_gate_itself_crashes(world, monkeypatch, capsys):
    cli = _cli()

    def boom(*args, **kwargs):
        raise RuntimeError("internal failure")

    monkeypatch.setattr(gate, "prepush_decision", boom)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert cli.main(["pre-push"]) == 1
    assert "refused" in capsys.readouterr().err


# ── the library is built on the shared layer ──────────────────────────────

def test_the_suite_library_uses_the_shared_layer_and_not_the_smoke_gate():
    source = (SCRIPTS_DIR / "lib" / "suite_gate.py").read_text(encoding="utf-8")
    cli_source = CLI_PATH.read_text(encoding="utf-8")
    assert "instruction_smoke_gate" not in source and "instruction_smoke_gate" not in cli_source
    for name in ("check_binding", "write_record", "changed_paths", "prepush_loop"):
        assert f"shared.{name}" in source
    assert not {"check_binding", "write_record", "read_record", "prepush_loop", "changed_paths"} & {
        n for n, v in vars(gate).items() if getattr(v, "__module__", None) == gate.__name__}


# ── mutation catalogue ────────────────────────────────────────────────────

@pytest.mark.skipif(os.environ.get("SUITE_GATE_MUTATION_CHILD") == "1", reason="running inside a mutant subprocess")
def test_the_catalogue_control_is_green_and_every_anchor_matches_once():
    import suite_gate_mutation_control as control

    assert len(control.CATALOGUE) == 52
    for name, mutant in control.CATALOGUE.items():
        source = (control.SCRIPTS_DIR.parent / mutant.relpath).read_text(encoding="utf-8")
        assert source.count(mutant.anchor) == 1, name
    assert control.run_control() == 0


# ── scripts index ─────────────────────────────────────────────────────────

def test_readme_lists_suite_gate_after_smoke_gate():
    rows = (SCRIPTS_DIR / "README.md").read_text(encoding="utf-8").splitlines()
    smoke = next(i for i, row in enumerate(rows) if row.startswith("| [instruction-smoke-gate.py]"))
    assert rows[smoke + 1].startswith("| [suite-gate.py](suite-gate.py) |")
