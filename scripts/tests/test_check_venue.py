"""Venue symmetry: cmd_dispatch, cmd_record_result, and cmd_verify_final (both its
per-stage re-verify and its [[final_check]] loop) resolve a stage's check venue
through the ONE shared resolver (SessionState.resolve_check_venue), so dispatch
and verification always observe the same tree instead of the venue-asymmetry
defect where dispatch wrote to delivery_worktree while verification silently
checked repo_root.

Two layers of proof, mirroring test_verify_cwd.py:
  - unit (argv capture): the bash -c string carries a `cd <venue> &&` prefix
    matching the declared venue at each of the three verify sites;
  - refusal: a declared delivery_worktree that does not exist on disk refuses
    the check (distinct from a check failure) without failing the stage or
    entering DIAGNOSING.
"""
import shlex
from argparse import Namespace

from agentctl import cli
from agentctl.dispatch import RunResult
from agentctl.state import (
    Actor,
    CheckKind,
    Criterion,
    FinalCheck,
    LandedSpec,
    GateRecord,
    Means,
    Node,
    Outcome,
    Partition,
    Route,
    SessionState,
    Stage,
    StageStatus,
    Subject,
    WeightClass,
)


def ns(**kw):
    return Namespace(**kw)


def _stage(verify_command, expected_exit=0, verify_venue="delivery",
           status=StageStatus.ACTIVE.value, index=1):
    return Stage(
        index=index, title="s1",
        subject=Subject(material="m", result="img"),
        means=Means(means="bash", method="run"),
        actor=Actor(executor="in_thread"),
        criterion=Criterion(
            criterion_type="measurable", done_criterion="c",
            verify_command=verify_command, expected_exit=expected_exit,
            verify_venue=verify_venue,
        ),
        outcome=Outcome(status=status),
    )


def _executing(sid, stage, repo_root=None, delivery_worktree=None):
    s = SessionState(
        session_id=sid, task_id="t",
        weight_class=WeightClass.SUBSTANTIVE.value, route=Route.SPAWN.value,
        node=Node.EXECUTING.value, repo_root=repo_root,
        delivery_worktree=delivery_worktree,
        approval=GateRecord("plan_approval", armed=True, passed=True),
        partition=Partition(m1=True, verdict="recommended"),
        stages=[stage],
    )
    s.current_stage = 1
    return s


def _verifying(sid, stages, repo_root=None, delivery_worktree=None, final_check=None):
    return SessionState(
        session_id=sid, task_id="t",
        weight_class=WeightClass.SUBSTANTIVE.value, route=Route.SPAWN.value,
        node=Node.VERIFYING.value, repo_root=repo_root,
        delivery_worktree=delivery_worktree,
        approval=GateRecord("plan_approval", armed=True, passed=True),
        partition=Partition(m1=True, verdict="recommended"),
        stages=stages,
        final_check=final_check or [],
    )


class _Capture:
    """Captures the single argv of the one call expected in a cmd_record_result test."""

    def __init__(self, code=0):
        self.code, self.argv = code, None

    def __call__(self, argv):
        self.argv = argv
        return RunResult(self.code, stdout="", stderr="")


class _CaptureAll:
    """Captures every argv across cmd_verify_final's stage + final_check loops."""

    def __init__(self, code=0):
        self.code, self.calls = code, []

    def __call__(self, argv):
        self.calls.append(argv)
        return RunResult(self.code, stdout="", stderr="")


# --- cmd_record_result resolves the declared venue, symmetric with dispatch ----

def test_record_result_verifies_in_delivery_worktree(store, tmp_path):
    repo_root = tmp_path / "repo"
    worktree = tmp_path / "worktrees" / "w1"
    worktree.mkdir(parents=True)
    cap = _Capture()
    s = _executing("v1", _stage("pytest -q"), repo_root=str(repo_root),
                    delivery_worktree=str(worktree))
    store.save(s)
    cli.cmd_record_result(
        ns(session="v1", status="passed", actual="ok", control=None,
           observation="ran it and the produced output matched"),
        store=store, runner=cap,
    )
    assert cap.argv[:2] == ["bash", "-c"]
    assert cap.argv[2] == f"cd {shlex.quote(str(worktree))} && pytest -q"


def test_no_delivery_worktree_is_byte_identical_to_repo_root_cwd(store):
    """Regression control: with delivery_worktree unset (the common case — 152/171
    existing plans), adding verify_venue (default "delivery") must not change a
    single byte of the executed command versus the pre-fix, repo_root-only path."""
    cap = _Capture()
    s = _executing("v2", _stage("pytest -q"), repo_root="/abs/the repo")
    store.save(s)
    cli.cmd_record_result(
        ns(session="v2", status="passed", actual="ok", control=None,
           observation="ran it and the produced output matched"),
        store=store, runner=cap,
    )
    assert cap.argv == ["bash", "-c", "cd '/abs/the repo' && pytest -q"]


# --- cmd_verify_final: per-stage re-verify and [[final_check]] loop -------------

def test_verify_final_stage_reverify_uses_delivery_worktree(store, tmp_path):
    repo_root = tmp_path / "repo"
    worktree = tmp_path / "worktrees" / "w3"
    worktree.mkdir(parents=True)
    cap = _CaptureAll()
    stage = _stage("pytest -q", status=StageStatus.PASSED.value)
    s = _verifying("v3", [stage], repo_root=str(repo_root),
                    delivery_worktree=str(worktree))
    store.save(s)
    d = cli.cmd_verify_final(ns(session="v3"), store=store, runner=cap)
    assert d.ok is True
    bash_cmd = ["bash", "-c", f"cd {shlex.quote(str(worktree))} && pytest -q"]
    assert bash_cmd in cap.calls, f"expected {bash_cmd!r} in calls; got {cap.calls!r}"


def test_final_check_defaults_to_delivery_worktree(store, tmp_path):
    repo_root = tmp_path / "repo"
    worktree = tmp_path / "worktrees" / "w4"
    worktree.mkdir(parents=True)
    cap = _CaptureAll()
    stage = _stage("true", status=StageStatus.PASSED.value)
    fc = FinalCheck(command="pytest -q")  # venue unset -> default "delivery"
    s = _verifying("v4", [stage], repo_root=str(repo_root),
                    delivery_worktree=str(worktree), final_check=[fc])
    store.save(s)
    d = cli.cmd_verify_final(ns(session="v4"), store=store, runner=cap)
    assert d.ok is True
    # last call is the final_check (the stage re-verify runs first).
    assert cap.calls[-1] == ["bash", "-c", f"cd {shlex.quote(str(worktree))} && pytest -q"]


def test_final_check_repo_root_venue_opt_in_uses_canon(store, tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    worktree = tmp_path / "worktrees" / "w5"
    worktree.mkdir(parents=True)
    cap = _CaptureAll()
    stage = _stage("true", status=StageStatus.PASSED.value)
    fc = FinalCheck(command="pytest -q", venue="repo_root")
    s = _verifying("v5", [stage], repo_root=str(repo_root),
                    delivery_worktree=str(worktree), final_check=[fc])
    store.save(s)
    d = cli.cmd_verify_final(ns(session="v5"), store=store, runner=cap)
    assert d.ok is True
    assert cap.calls[-1] == ["bash", "-c", f"cd {shlex.quote(str(repo_root))} && pytest -q"]


LINK = {"norm": {}, "norm_digest": "0" * 64, "grants": [], "depth": 1}


def _final_time_repo_root_stage():
    stage = _stage("pytest -q", status=StageStatus.PASSED.value)
    stage.criterion.verify_venue_at_final = "repo_root"
    return stage


def test_stage_reverify_at_final_time_venue_repo_root_runs_in_canon_when_unlinked(store, tmp_path):
    repo_root, worktree = tmp_path / "repo", tmp_path / "wt"
    repo_root.mkdir()
    worktree.mkdir()
    cap = _CaptureAll()
    store.save(_verifying("v7", [_final_time_repo_root_stage()], repo_root=str(repo_root),
                          delivery_worktree=str(worktree)))
    assert cli.cmd_verify_final(ns(session="v7"), store=store, runner=cap).ok
    assert ["bash", "-c", f"cd {shlex.quote(str(repo_root))} && pytest -q"] in cap.calls


def test_a_linked_childs_stage_reverify_ignores_the_inherited_final_time_venue(store, tmp_path):
    """A linked child never lands, so the tree its parent's final check names holds its change only
    after the parent lands it: its stage re-run observes its own delivery venue."""
    repo_root, worktree = tmp_path / "repo", tmp_path / "wt"
    repo_root.mkdir()
    worktree.mkdir()
    cap = _CaptureAll()
    child = _verifying("v8", [_final_time_repo_root_stage()], repo_root=str(repo_root),
                       delivery_worktree=str(worktree))
    child.parent_link = dict(LINK)
    store.save(child)
    assert cli.cmd_verify_final(ns(session="v8"), store=store, runner=cap).ok
    assert ["bash", "-c", f"cd {shlex.quote(str(worktree))} && pytest -q"] in cap.calls
    assert ["bash", "-c", f"cd {shlex.quote(str(repo_root))} && pytest -q"] not in cap.calls


def _child_with_plan_final_check(sid, repo_root, worktree, venue):
    child = _verifying(sid, [_stage("true", status=StageStatus.PASSED.value)],
                       repo_root=str(repo_root), delivery_worktree=str(worktree),
                       final_check=[FinalCheck(command="pytest -q", venue=venue)])
    child.parent_link = dict(LINK)
    return child


def test_a_linked_childs_plan_final_check_naming_repo_root_runs_in_its_delivery_worktree(store, tmp_path):
    """The child's plan copies the parent's `[[final_check]]`, which names `repo_root`; that tree
    holds the child's change only after the parent lands it, so the check runs where the change is."""
    repo_root, worktree = tmp_path / "repo", tmp_path / "wt"
    repo_root.mkdir()
    worktree.mkdir()
    cap = _CaptureAll()
    store.save(_child_with_plan_final_check("v9", repo_root, worktree, "repo_root"))
    assert cli.cmd_verify_final(ns(session="v9"), store=store, runner=cap).ok
    assert cap.calls[-1] == ["bash", "-c", f"cd {shlex.quote(str(worktree))} && pytest -q"]
    assert ["bash", "-c", f"cd {shlex.quote(str(repo_root))} && pytest -q"] not in cap.calls


def test_a_linked_childs_landed_check_still_asks_the_canonical_tree_whether_the_change_landed(store, tmp_path):
    """Pinned, not fixed: a child never lands, so its landed check cannot pass. The landed script
    renders against `repo_root` whatever the venue; refusing such a check at approval, or skipping it
    for a child, is a decision about the landed axis outside this stage's venue rule."""
    repo_root, worktree = tmp_path / "repo", tmp_path / "wt"
    repo_root.mkdir()
    worktree.mkdir()
    landed = Stage(
        index=1, title="s1", subject=Subject(material="m", result="img"),
        means=Means(means="bash", method="run"), actor=Actor(executor="in_thread"),
        criterion=Criterion(criterion_type="measurable", done_criterion="c",
                            verify_kind=CheckKind.LANDED.value,
                            landed=LandedSpec(target="main", delivered_stage=1)),
        outcome=Outcome(status=StageStatus.PASSED.value, delivered_head="deadbeef"),
    )
    child = _verifying("v11", [landed], repo_root=str(repo_root), delivery_worktree=str(worktree))
    child.parent_link = dict(LINK)
    store.save(child)
    cap = _CaptureAll(code=1)
    d = cli.cmd_verify_final(ns(session="v11"), store=store, runner=cap)
    assert d.ok is False
    assert any("landed check" in f for f in d.data["failures"])
    assert any(str(repo_root) in call[-1] for call in cap.calls)


# --- refusal: a declared but missing venue refuses without failing the stage ----

def test_missing_delivery_worktree_refuses_without_failing_stage(store, tmp_path):
    cap = _Capture()
    missing = str(tmp_path / "does-not-exist")
    s = _executing("v6", _stage("pytest -q"), repo_root="/repo",
                    delivery_worktree=missing)
    store.save(s)
    d = cli.cmd_record_result(
        ns(session="v6", status="passed", actual="ok", control=None,
           # the venue is missing, so pytest -q never runs (asserted below): what a
           # controller could have compared here is the produced work itself.
           observation="nothing was run: read the files the stage produced against done criterion c by hand"),
        store=store, runner=cap,
    )
    assert d.ok is False
    assert d.action == "fix_venue"
    assert cap.argv is None  # refusal short-circuits before the check ever runs
    reloaded = store.load("v6")
    assert reloaded.stage(1).outcome.status != StageStatus.FAILED.value
    assert reloaded.node != Node.DIAGNOSING.value


# --- approve re-derives the venue from a plan edited in place at PLAN_READY ----

def test_approve_rederives_venue_from_edited_plan(store, tmp_path, fixtures_dir):
    """The plan-review cycle answers a REVISE verdict by editing plan_path IN
    PLACE at the deliberately plan-mutable PLAN_READY, which is exactly how a
    plan acquires a delivery worktree it did not declare at submit time. The
    approve-path refresh already copies each stage's verify_venue from those
    edited bytes, so leaving the state-level fields those venues RESOLVE against
    stale is the worst instance of the asymmetry: the gate attests to a delivery
    venue the session then never uses."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    worktree = tmp_path / "wt"
    worktree.mkdir()
    plan_path = tmp_path / "plan.toml"
    submitted = (fixtures_dir / "plan_two_stage.toml").read_text().replace(
        "[meta]\n", f'[meta]\nrepo_root = "{repo_root}"\n', 1
    )
    plan_path.write_text(submitted)

    sid = "av1"
    cli.cmd_start(ns(session=sid, task="venue", goal="", done_criterion="",
                     criterion_type="measurable", recursion_depth=0), store=store)
    cli.cmd_classify(ns(session=sid, chat=False, changed_lines=200, files=5,
                        wall_clock_min=60, tracker_key=None, architectural=True,
                        external_effect=False, new_dependency=False,
                        public_api_change=False), store=store)
    cli.cmd_plan(ns(session=sid), store=store)
    cli.cmd_submit_plan(ns(session=sid, plan=str(plan_path)), store=store)
    assert store.load(sid).delivery_worktree is None

    plan_path.write_text(
        submitted.replace("[meta]\n", f'[meta]\ndelivery_worktree = "{worktree}"\n', 1)
    )

    d = cli.cmd_approve(ns(session=sid, by="user"), store=store)
    assert d.ok is True, d.detail

    state = store.load(sid)
    assert state.delivery_worktree == str(worktree)
    assert state.resolve_check_venue("delivery") == str(worktree)


def test_approve_records_the_venue_settings_digests(store, tmp_path, fixtures_dir):
    worktree = tmp_path / "wt"
    (worktree / ".claude").mkdir(parents=True)
    (worktree / ".claude" / "settings.json").write_text("{}")
    plan_path = tmp_path / "plan.toml"
    plan_path.write_text((fixtures_dir / "plan_two_stage.toml").read_text().replace(
        "[meta]\n", f'[meta]\ndelivery_worktree = "{worktree}"\n', 1
    ))
    sid = "av2"
    cli.cmd_start(ns(session=sid, task="venue", goal="", done_criterion="",
                     criterion_type="measurable", recursion_depth=0), store=store)
    cli.cmd_classify(ns(session=sid, chat=False, changed_lines=200, files=5,
                        wall_clock_min=60, tracker_key=None, architectural=True,
                        external_effect=False, new_dependency=False,
                        public_api_change=False), store=store)
    cli.cmd_plan(ns(session=sid), store=store)
    cli.cmd_submit_plan(ns(session=sid, plan=str(plan_path)), store=store)

    assert cli.cmd_approve(ns(session=sid, by="user"), store=store).ok

    assert store.load(sid).venue_settings_at_approve == {
        ".claude/settings.json": "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
        ".claude/settings.local.json": "absent",
    }
