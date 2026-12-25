"""The command of the engine that runs the final checks of a plan before their record."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from argparse import Namespace
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import netns_process  # noqa: E402
from agentctl import check_cache, cli, toml_emit  # noqa: E402
from agentctl.check_cache import check_key  # noqa: E402
from agentctl.cli_common import _VenueSnapshot, _venue_tree_identity  # noqa: E402
from agentctl.state import Node  # noqa: E402
import test_final_check_landing_record as recorded  # noqa: E402
import test_landed_check_verify as landed_tests  # noqa: E402
from test_land_branch_landing_record import _git  # noqa: E402

SID = "final-checks"
RUN_TIMEOUT_S = 180
OTHER_DIGEST = "b" * 64


@pytest.fixture
def repo(tmp_path):
    """A repository with one commit, which is the venue of the checks of the session."""
    clone = tmp_path / "clone"
    _git("init", "--quiet", "-b", "main", str(clone), cwd=tmp_path)
    (clone / "seed.txt").write_text("seed\n", encoding="utf-8")
    _git("add", "seed.txt", cwd=clone)
    _git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "seed", cwd=clone)
    return SimpleNamespace(clone=clone, tmp_path=tmp_path)


def _namespace():
    """The run needs the namespace of the helper; where the machine gives none, the test
    fails and names the reason instead of stopping as skipped."""
    reason = netns_process.unavailable_reason()
    if reason is not None:
        pytest.fail(f"the helper gives no namespace on this machine: {reason}")


def _checks(*tables):
    """The final checks as the loader of the engine makes them for a plan."""
    final_checks = []
    for table in tables:
        check = {"command": "true", "expected_exit": 0, "venue": "delivery"} | table
        if "landing_record" in table or table.get("kind") == "landed":
            del check["command"], check["expected_exit"]
            if table.get("kind") == "landed":
                del check["venue"]
        final_checks.append(check)
    doc = recorded.parse_plan(recorded._plan({"kind": "shell"}, stages=1) | {
        "final_check": final_checks,
    })
    return list(doc.meta.final_check)


def _session(repo, checks, *, node=Node.EXECUTING.value, digest=None, cache=None):
    state = replace(
        recorded._session(repo, checks), session_id=SID,
        node=Node.EXECUTING.value if node == Node.CLOSED.value else node,
        accepted_plan_digest=digest, check_cache={} if cache is None else cache,
    )
    if node == Node.CLOSED.value:
        state.parent_link = {"parent_session": "parent", "stage_index": 1, "depth": 1}
        state.node = node
        state.check_invariants()
    return state


def _plan_file(tmp_path, checks, name="plan.toml"):
    """A plan file of the engine that declares `checks` and one stage."""
    path = tmp_path / name
    tables = [
        {key: value for key, value in vars(check).items()
         if key in ("command", "expected_exit", "venue", "label", "cacheable")}
        for check in checks
    ]
    plan = recorded._plan({"kind": "shell"}) | {"final_check": tables}
    path.write_text(toml_emit.dumps(plan), encoding="utf-8")
    return path


def _environment(tmp_path):
    """The home of a test for the engine: the session of the harness is not handed over,
    so a command reads the session it is given."""
    return {**recorded._engine_env(tmp_path), "PATH": os.environ["PATH"]}


def _run(tmp_path, *arguments):
    """The real command, started as its own process through the helper that isolates it.
    Returns its exit code, the directive it printed and the lines it wrote."""
    _namespace()
    result = netns_process.run(
        [sys.executable, str(recorded.ENGINE), "run-final-checks", *arguments],
        env=_environment(tmp_path), capture_output=True, text=True, timeout=RUN_TIMEOUT_S,
    )
    return SimpleNamespace(
        code=result.returncode, stderr=result.stderr,
        directive=json.loads(result.stdout) if result.stdout.strip() else {},
        lines=[line for line in result.stderr.splitlines() if line.startswith(("final_check:", "run-final-checks:"))],
    )


def _bytes(tmp_path):
    return (recorded._store(tmp_path).root / f"{SID}.json").read_bytes()


def _refused_run(tmp_path, state, *arguments):
    """The command refused: exit 2, the reason in its directive, the record of the session
    the same bytes as before."""
    recorded._store(tmp_path).save(state)
    before = _bytes(tmp_path)
    run = _run(tmp_path, "--session", SID, *arguments)
    assert run.code == 2, (run.code, run.stderr)
    assert run.directive["ok"] is False, run.directive
    assert _bytes(tmp_path) == before
    return run


def _events(tmp_path):
    return [entry for entry in recorded._store(tmp_path).load(SID).history
            if entry.get("event") == "final_checks_run"]


# --- the run with --installed ---------------------------------------------------


def test_the_installed_checks_pass_each_on_its_own_line_and_the_run_is_kept_in_the_history(repo, tmp_path):
    checks = _checks({"label": "green"}, {"label": "code", "command": "exit 3", "expected_exit": 3})
    recorded._store(tmp_path).save(_session(repo, checks, digest="a" * 64))
    before = recorded._store(tmp_path).load(SID)

    run = _run(tmp_path, "--session", SID, "--installed")

    assert run.code == 0, run.stderr
    assert run.lines[:2] == ["final_check:1 'green' PASSED", "final_check:2 'code' PASSED"]
    assert re.fullmatch(
        rf"run-final-checks: form=installed plan={'a' * 64} started=\d+(\.\d+)? exit=0 not_run=0",
        run.lines[-1]), run.lines[-1]
    after = recorded._store(tmp_path).load(SID)
    assert after.history[:len(before.history)] == before.history
    [event] = after.history[len(before.history):]
    assert event.pop("started_at") > 0 and event.pop("ts")
    assert event == {
        "event": "final_checks_run", "form": "installed", "plan_digest": "a" * 64,
        "exit_code": 0,
        "checks": [
            {"check": "final_check:1", "label": "green", "outcome": "passed", "reason": ""},
            {"check": "final_check:2", "label": "code", "outcome": "passed", "reason": ""},
        ],
    }
    kept = ("history", "_loaded_history_len")
    assert ({k: v for k, v in vars(after).items() if k not in kept}
            == {k: v for k, v in vars(before).items() if k not in kept}), "other bytes changed"


def test_a_failed_check_gives_the_exit_code_1_and_the_run_goes_on(repo, tmp_path):
    checks = _checks({"label": "red", "command": "false"}, {"label": "green"})
    recorded._store(tmp_path).save(_session(repo, checks, digest="a" * 64))

    run = _run(tmp_path, "--session", SID, "--installed")

    assert run.code == 1, run.stderr
    assert run.lines[:2] == ["final_check:1 'red' FAILED: exit code is 1, not 0",
                             "final_check:2 'green' PASSED"]
    assert " exit=1 " in run.lines[-1], run.lines[-1]
    [event] = _events(tmp_path)
    assert [check["outcome"] for check in event["checks"]] == ["failed", "passed"]
    assert event["exit_code"] == 1


def test_a_command_that_cannot_be_started_is_reported_with_the_reason_of_the_engine_and_the_run_goes_on(
        repo, tmp_path, monkeypatch):
    from agentctl import cli_run_checks
    checks = _checks({"label": "lost"}, {"label": "green", "command": "exit 0"})
    recorded._store(tmp_path).save(_session(repo, checks, digest="a" * 64))
    calls = []

    def cannot_start(command, expected_exit, runner, cwd=None):
        calls.append(command)
        if command == "true":
            raise OSError("no such directory to start it in")
        return True, SimpleNamespace(returncode=0)

    monkeypatch.setattr(cli_run_checks, "_run_check", cannot_start)
    directive = cli_run_checks.cmd_run_final_checks(
        Namespace(session=SID, installed=True, plan=None),
        store=recorded._store(tmp_path), runner=None)

    assert directive.data["exit_code"] == 1, directive.data
    assert directive.data["lines"][:2] == [
        "final_check:1 'lost' RAISED: OSError: no such directory to start it in",
        "final_check:2 'green' PASSED"]
    assert calls == ["true", "exit 0"]


def test_equal_checks_run_once_and_checks_that_differ_run_each(repo, tmp_path, monkeypatch):
    from agentctl import cli_run_checks
    checks = _checks({"label": "first"}, {"label": "again"}, {"label": "other", "command": "false"},
                      {"label": "other exit", "command": "false", "expected_exit": 1})
    recorded._store(tmp_path).save(_session(repo, checks, digest="a" * 64))
    calls = []

    def stand_in(command, expected_exit, runner, cwd=None):
        calls.append((command, expected_exit))
        return True, SimpleNamespace(returncode=expected_exit)

    monkeypatch.setattr(cli_run_checks, "_run_check", stand_in)
    directive = cli_run_checks.cmd_run_final_checks(
        Namespace(session=SID, installed=True, plan=None),
        store=recorded._store(tmp_path), runner=None)

    assert calls == [("true", 0), ("false", 0), ("false", 1)], calls
    assert [line.rsplit(" ", 1)[-1] for line in directive.data["lines"][:4]] == ["PASSED"] * 4


def test_a_refused_check_does_not_stop_the_run_and_the_next_check_runs(repo, tmp_path):
    checks = _checks(
        {"label": "no record", "kind": "landing_record",
         "landing_record": {"delivered_stage": 1, "least_free_bytes": 1}},
        {"label": "green", "command": "exit 0"})
    recorded._store(tmp_path).save(_session(repo, checks, digest="a" * 64))

    run = _run(tmp_path, "--session", SID, "--installed")

    assert run.code == 1, run.stderr
    assert len(run.lines) == 3, run.stderr
    assert run.lines[0].startswith("final_check:1 'no record' REFUSED: "), run.lines
    assert run.lines[1] == "final_check:2 'green' PASSED", run.lines
    assert [check["outcome"] for check in _events(tmp_path)[0]["checks"]] == ["refused", "passed"]


def _session_with_a_landed_check(tmp_path, label, deliver=None):
    """A session whose installed checks are a check of the landed kind about stage 1 and a
    check with a command, in a clone with a remote; its stage 1 delivered the commit that
    `deliver` makes, or the head of the clone."""
    (tmp_path / "landed").mkdir()
    work = landed_tests.make_repo_with_remote(tmp_path / "landed")
    checks = _checks({"kind": "landed", "label": label,
                      "landed": {"target": "main", "remote": "origin", "delivered_stage": 1}},
                     {"label": "green"})
    state = _session(SimpleNamespace(clone=work), checks, digest="a" * 64)
    head = deliver(work) if deliver else landed_tests.rev_parse(work)
    state.stages[0] = replace(state.stages[0], outcome=replace(
        state.stages[0].outcome, delivered_head=head))
    recorded._store(tmp_path).save(state)
    return work


def test_a_check_of_the_landed_kind_passes_with_the_flag_on_a_commit_the_target_holds(tmp_path):
    """A check without a command of the third kind runs with the flag through the function
    of the engine, and passes on a commit that main and origin/main hold."""
    _session_with_a_landed_check(tmp_path, "on main")

    run = _run(tmp_path, "--session", SID, "--installed")

    assert run.code == 0, run.stderr
    assert run.lines[:2] == ["final_check:1 'on main' PASSED", "final_check:2 'green' PASSED"]


def test_a_check_of_the_landed_kind_fails_with_the_flag_on_a_commit_the_target_does_not_hold(tmp_path):
    """The same check fails on a commit that main holds and origin/main does not, and the
    run goes on to the check with a command."""
    _session_with_a_landed_check(
        tmp_path, "on origin", lambda work: landed_tests.commit(work, "not pushed"))

    run = _run(tmp_path, "--session", SID, "--installed")

    assert run.code == 1, run.stderr
    assert run.lines[:2] == ["final_check:1 'on origin' FAILED: exit code is 1", "final_check:2 'green' PASSED"]


def test_the_run_reads_no_cached_green_and_writes_none(repo, tmp_path):
    checks = _checks({"label": "green"})
    green = {"key-of-a-green": {"at": "2026-12-25T00:00:00", "label": "green"}}
    recorded._store(tmp_path).save(_session(repo, checks, digest="a" * 64, cache=green))

    run = _run(tmp_path, "--session", SID, "--installed")

    assert run.code == 0, run.stderr
    assert recorded._store(tmp_path).load(SID).check_cache == green


# --- the run without the flag, from a plan file --------------------------------


def test_without_the_flag_the_checks_read_from_the_file_run_and_no_check_with_a_command_runs(
        repo, tmp_path):
    checks = _checks({"label": "green"}, {"label": "red", "command": "false"})
    recorded._store(tmp_path).save(_session(repo, [], node=Node.PLAN_READY.value))
    plan = _plan_file(tmp_path, checks)

    run = _run(tmp_path, "--session", SID, "--plan", str(plan))

    assert run.code == 0, run.stderr
    assert run.lines[:2] == [
        "final_check:1 'green' NOT RUN: a check with a command runs only with --installed",
        "final_check:2 'red' NOT RUN: a check with a command runs only with --installed"]
    assert f"run-final-checks: form=file plan={recorded._digest(plan)} " in run.lines[-1], run.lines[-1]
    assert " exit=0 not_run=2" in run.lines[-1], run.lines[-1]


def test_without_the_flag_a_check_of_the_landed_kind_is_read_and_names_why_it_refused(repo, tmp_path):
    """A check without a command of the landed kind is read without the flag too: on a session
    whose stage froze no commit, the line of the check holds the refusal of the engine."""
    recorded._store(tmp_path).save(_session(repo, [], node=Node.PLAN_READY.value))
    plan = tmp_path / "plan.toml"
    plan.write_text(toml_emit.dumps(recorded._plan({
        "kind": "landed", "label": "on main",
        "landed": {"target": "main", "remote": "origin", "delivered_stage": 1}})), encoding="utf-8")

    run = _run(tmp_path, "--session", SID, "--plan", str(plan))

    assert run.code == 1, run.stderr
    assert len(run.lines) == 2, run.lines
    assert run.lines[0].startswith(
        "final_check:1 'on main' REFUSED: stage 1 has not yet frozen a delivered commit"), run.lines[0]
    assert f"form=file plan={recorded._digest(plan)} " in run.lines[1], run.lines[1]
    assert " not_run=0" in run.lines[1], run.lines[1]


def test_a_session_without_a_record_is_refused(tmp_path):
    run = _run(tmp_path, "--session", SID, "--installed")

    assert run.code == 2 and "has no record" in run.directive["detail"], run.directive


# --- the four refusals of the command ------------------------------------------


def test_a_file_with_another_digest_than_the_plan_the_session_accepted_is_refused(repo, tmp_path):
    plan = _plan_file(tmp_path, _checks({"label": "green"}))

    run = _refused_run(tmp_path, _session(repo, [], digest=OTHER_DIGEST),
                       "--plan", str(plan))

    assert f"is {recorded._digest(plan)}, and session '{SID}' accepted the plan with digest {OTHER_DIGEST}" \
        in run.directive["detail"], run.directive
    assert not _events(tmp_path)


def test_the_plan_installed_on_a_session_at_another_node_is_refused_with_the_flag(repo, tmp_path):
    run = _refused_run(
        tmp_path, _session(repo, _checks(), node=Node.VERIFYING.value, digest="a" * 64), "--installed")

    assert "only on a session at APPROVED or EXECUTING; node is VERIFYING" in run.directive["detail"], run.directive


def test_a_plan_file_on_a_closed_session_is_refused(repo, tmp_path):
    plan = _plan_file(tmp_path, _checks({"label": "green"}))

    run = _refused_run(tmp_path, _session(repo, [], node=Node.CLOSED.value), "--plan", str(plan))

    assert f"session '{SID}' was closed by `agentctl close-child`" in run.directive["detail"], run.directive


def test_a_file_the_loader_refuses_is_refused_on_an_open_session(repo, tmp_path):
    broken = tmp_path / "broken.toml"
    broken.write_text("[meta\n", encoding="utf-8")

    run = _refused_run(tmp_path, _session(repo, [], node=Node.PLAN_READY.value), "--plan", str(broken))

    assert "refused by the loader" in run.directive["detail"], run.directive
    assert not _events(tmp_path)


# --- what a run leaves behind ---------------------------------------------------


def _green_for_each(places, checks):
    """A green result in the cache for each check with a command, keyed as the final
    verification keys it: by the place, the tree, the command and the exit code."""
    greens = {}
    for fc in checks:
        place = places[fc.venue]
        snapshot = _VenueSnapshot()
        try:
            tree = _venue_tree_identity(place, None, snapshot)
        finally:
            snapshot.close()
        greens[check_key(place, tree, fc.command, fc.expected_exit)] = {"at": 1.0, "label": fc.label}
    return greens


def test_a_command_leaves_one_mark_for_two_equal_checks_and_two_for_checks_differing_in_one_part(
        repo, tmp_path):
    """How many times a command runs is read from a file it appends a line to at each of its
    runs: one line for two checks equal in the place, the tree, the command, the exit code
    and the declared reads, and two for two checks that differ in one of them. A green in
    the cache stops no run, the cache is the same after the run, and the command of
    verification of a stage leaves no mark of its own."""
    other = tmp_path / "other"
    shutil.copytree(repo.clone, other)
    places = {"delivery": str(other), "repo_root": str(repo.clone)}
    stage_mark = tmp_path / "mark-of-stage"
    pairs = [
        ("nothing", {}, 1),
        ("the place", {"venue": "repo_root"}, 2),
        ("the command", {}, 2),
        ("the exit code", {"expected_exit": 3}, 2),
        ("the declared reads", {"verify_reads": ["seed.txt"]}, 2),
    ]
    tables, expected = [], []
    for number, (part, change, runs) in enumerate(pairs, 1):
        mark = tmp_path / f"mark-{number}"
        first = {"label": f"{number}a {part}", "command": f"echo run >> '{mark}'", "cacheable": True}
        second = first | change
        if part == "the command":
            second["command"] += "; :"
        tables += [first, second | {"label": f"{number}b {part}"}]
        expected.append((f"mark-{number}", runs))
    checks = _checks(*tables)
    state = _session(repo, checks, digest="a" * 64, cache=_green_for_each(places, checks))
    state.delivery_worktree = str(other)
    state.stages[0] = replace(state.stages[0], criterion=replace(
        state.stages[0].criterion, verify_command=f"echo stage >> '{stage_mark}'"))
    recorded._store(tmp_path).save(state)

    run = _run(tmp_path, "--session", SID, "--installed")

    assert run.code == 1, run.stderr
    marks = [(mark.name, len(mark.read_text(encoding="utf-8").splitlines()))
             for mark in sorted(tmp_path.glob("mark-[0-9]"))]
    assert marks == expected, marks
    assert "final_check:8 '4b the exit code' FAILED: exit code is 0, not 3" in run.lines, run.lines
    assert not stage_mark.exists(), f"the command of verification of a stage left {stage_mark}"
    assert recorded._store(tmp_path).load(SID).check_cache == state.check_cache


def test_after_a_run_the_final_verification_decides_each_check_as_it_would_have_without_the_run(
        repo, tmp_path):
    """Two sessions hold the same installed checks and a green in the cache for each of them;
    the command runs on one of them only. The final verification then decides the checks of
    both the same way, and the cache of the session of the run is the one it had."""
    checks = _checks({"label": "green", "command": "exit 0", "cacheable": True},
                     {"label": "red", "command": "false", "cacheable": True})
    state = _session(repo, checks, digest="a" * 64,
                     cache=_green_for_each({"delivery": str(repo.clone)}, checks))
    homes = {"ran": tmp_path, "not ran": tmp_path / "not-ran"}
    homes["not ran"].mkdir()
    for home in homes.values():
        recorded._engine_env(home)
        recorded._store(home).save(state)

    run = _run(homes["ran"], "--session", SID, "--installed")

    assert run.lines[:2] == ["final_check:1 'green' PASSED",
                             "final_check:2 'red' FAILED: exit code is 1, not 0"], run.stderr
    assert recorded._store(homes["ran"]).load(SID).check_cache == state.check_cache
    decided = {}
    for name, home in homes.items():
        store = recorded._store(home)
        store.save(replace(store.load(SID), node=Node.VERIFYING.value))
        cli.cmd_verify_final(Namespace(session=SID), store=store)
        decided[name] = [(entry["check"], entry["decision"], entry["reason"])
                         for entry in store.load(SID).history
                         if entry.get("event") == "verify_final_check"
                         and entry["check"].startswith("final_check:")]
    from_cache = [("final_check:1", check_cache.HIT, "session_cache"),
                  ("final_check:2", check_cache.HIT, "session_cache")]
    assert decided == {"ran": from_cache, "not ran": from_cache}, decided
