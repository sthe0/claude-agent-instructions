"""The recorded cases in which a linked child was refused or stuck, run with linking on.

`fixtures/child_link_cases.toml` holds one entry per recorded case (state, refusal, cause and
the behaviour expected with the link on). `test_link_case[Cnn]` stands the case's recorded
state up through a real spawn (`spawn-specialist.py main`, its launch stubbed) and walks the child
on through the engine's own verbs, asserting the fact that case recorded as the missing one: the
refusal or stall no longer arises. A case whose child never reaches the recorded refusal (it is
started on the user's approved sub-plan and neither plans nor reviews) drives the start route and
the in-order departure route and asserts the refusal arises on neither.

The tests run with the spawn as `agentctl.config.child_contour_linking_enabled` decides it. The
mutant `child_link_off` (`order_agreement_mutants.py`) makes that resolver answer off, so every
spawn below is unlinked. Each case asserts on its own link-on fact; an assertion that only checks
a precondition of that fact (the child is linked, a handoff exists) is labelled `LINK:`, the
one that checks the behaviour the case recorded `BEHAVIOUR:`, and a `CONTROL:` one shows that the
verdict is not one any plan would get.

State written through the library, not through a verb (everything else goes through the verbs):
the parent's review-round count (`task_accumulator.add`: C02, C03, C05-C08, C10); the user's
approved sub-plan of the parent's stage 1 (`hold_subplan`, which writes the planning child's
holder session and the parent's reconstruction, confirmation and approval records: C03, C04, C07,
C08, C10); the transcript file a resume needs (`_write_transcript`: C04, C09, C14). C14's parent side goes
through `adopt-escalation`, the critique, `normalize` and `replan --plan` of the parent; the
parent's approval of that new plan version (a plan review and the user's approval) is not run, so
the re-dispatch that follows is made from the parent at PLAN_READY.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from agentctl import cli, gates, norm_handoff, task_accumulator
from agentctl.config import CHILD_CONTOUR_LINKING_ENV
from agentctl.dispatch import RunResult
from agentctl.plan import load_plan
from agentctl.stage_norm import StageNorm
from agentctl.state import Node
from agentctl.store import FileStateStore
from conftest import STAGE_OBSERVATIONS, SUBSTANTIVE_ORDER, declare_venue
from order_agreement_mutants import mutant  # noqa: F401  (autouse: plants ORDER_AGREEMENT_MUTANT)
from test_approved_subplan_child_start import (  # noqa: F401  (resume_world is a fixture)
    _escalate, dispatch, hold_subplan, parent_at_executing_through_the_verbs, resume_world,
)
import test_child_session_reuse as reuse
from test_child_approval import FIXTURE as PLAN_FIXTURE
from test_norm_handoff import HANDOFF_ENV, SPAWN, _Launched, _executing, _read_exported, _spawn, _start, ns

CASES_FILE = Path(__file__).resolve().parent / "fixtures" / "child_link_cases.toml"
CASES = {c["id"]: c for c in tomllib.loads(CASES_FILE.read_text(encoding="utf-8"))["case"]}
OWN_ENV = reuse.OWN_ENV
PARENT = "lk-parent"

SIMPLE_CHECK = "python3 -m pytest -q mod.py"
SIMPLE_NEGCTL = "python3 -m pytest -q mod.py -k no_such_test"
VARIABLE_CHECK = "F=mod.py; python3 -m pytest -q $F | tail -n 3"
VARIABLE_NEGCTL = "F=mod.py; python3 -m pytest -q $F -k no_such_test | tail -n 3"
SUBSTITUTION_CHECK = "python3 -m pytest -q $(ls mod.py) | tail -n 3"
SUBSTITUTION_NEGCTL = "python3 -m pytest -q $(ls mod.py) -k no_such_test | tail -n 3"
SHELL_CHECK = "LOG=$(mktemp) python3 -m pytest -q mod.py | tail -n 3 | tee $LOG"
SHELL_NEGCTL = "LOG=$(mktemp) python3 -m pytest -q mod.py -k no_such_test | tail -n 3"


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    for name in ("AGENT_RECURSION_DEPTH", "AGENTCTL_PARENT_DIFFICULTY", HANDOFF_ENV, OWN_ENV):
        monkeypatch.delenv(name, raising=False)
    norms = tmp_path / "norms"
    norms.mkdir()
    monkeypatch.setenv("AGENTCTL_NORM_ROOTS", str(norms))
    monkeypatch.setenv("AGENTCTL_REPLAN_AUTHORIZATION", "0")


def _parent_plan_text(venued, venue, *, verify, negctl, delivery=None) -> str:
    """The shared two-stage plan with stage 1 given `verify` and `negctl` (checks no other fixture
    states), a write grant for the venue `venue`, and, with `delivery`, the two venues of a stage
    checked in its delivery worktree and finally at the repository root."""
    head, sep, tail = (venued / "plan_two_stage.toml").read_text(encoding="utf-8").partition("\n[[stage]]")
    fields = (f"verify_command = {json.dumps(verify)}\nnegative_control = {json.dumps(negctl)}\n"
              f'grants = {{ add_dirs = [{{ path = {json.dumps(str(venue))}, mode = "write" }}] }}\n')
    if delivery is not None:
        head = head.replace("[meta]\n", f"[meta]\ndelivery_worktree = {json.dumps(str(delivery))}\n", 1)
        fields += 'verify_venue = "delivery"\nverify_venue_at_final = "repo_root"\n'
    return head + sep + tail.replace("depends_on = []\n", "depends_on = []\n" + fields, 1)


class ChildDriver:
    """The walk of a linked child's own engine session through the verbs: its plan, its approval on
    the parent's norm, its failure and its departure. `store` holds the parent and the child."""

    def __init__(self, store, tmp_path, venue, *, verify=SIMPLE_CHECK, negctl=SIMPLE_NEGCTL):
        self.store, self.tmp, self.venue, self.verify, self.negctl = store, tmp_path, venue, verify, negctl
        self.delivery = tmp_path / "delivery"

    def state(self, sid):
        return self.store.load(sid)

    def child_plan(self, record, name="child.toml", *, verify=None, negctl=None, final=None,
                   venues=False, final_venue=None) -> str:
        """A one-stage plan of the child's own for stage 1: its checks copied from the parent's stage
        and an order that names the parent's norm (`record` is the handoff the child holds). With
        `venues` it declares the parent plan's two venues, its stage check at the delivery venue
        and, copied from the parent's stage, the final-time venue `repo_root`; `final_venue` sets
        the venue of the plan-level final check."""
        digest = record["norm_digest"] if record else "f" * 64
        verify = self.verify if verify is None else verify
        negctl = self.negctl if negctl is None else negctl
        final = verify if final is None else final
        head, sep, tail = PLAN_FIXTURE.read_text(encoding="utf-8").partition("\n[[stage]]")
        stage_fields = f"verify_command = {json.dumps(verify)}\nnegative_control = {json.dumps(negctl)}\n"
        if venues:
            head = head.replace("[meta]\n", f"[meta]\nrepo_root = {json.dumps(str(self.venue))}\n"
                                f"delivery_worktree = {json.dumps(str(self.delivery))}\n", 1)
            stage_fields += 'verify_venue = "delivery"\nverify_venue_at_final = "repo_root"\n'
        stage = tail.partition("\n[[stage]]")[0].replace("depends_on = []\n", "depends_on = []\n" + stage_fields, 1)
        order = SUBSTANTIVE_ORDER.replace("functional_place =", f'parent_norm = "{digest}"\nfunctional_place =')
        venue_line = f"venue = {json.dumps(final_venue)}\n" if final_venue else ""
        text = (head + "\n" + order + sep + stage
                + f"\n[[final_check]]\ncommand = {json.dumps(final)}\nexpected_exit = 0\n{venue_line}")
        path = self.tmp / name
        path.write_text(declare_venue(text, self.venue), encoding="utf-8")
        return str(path)

    def submit(self, sid, plan):
        cli.cmd_classify(ns(session=sid, chat=False, changed_lines=200, files=5, wall_clock_min=60,
                            tracker_key=None, architectural=True, external_effect=False,
                            new_dependency=False, public_api_change=False, title=None), store=self.store)
        cli.cmd_plan(ns(session=sid, reconstruction=None), store=self.store)
        return self.resubmit(sid, plan)

    def resubmit(self, sid, plan):
        """Submit another plan version in the session `submit` already classified and planned."""
        return cli.cmd_submit_plan(ns(session=sid, plan=plan), store=self.store)

    def approve_by_agent(self, sid):
        return cli.cmd_approve(ns(session=sid, by="agent"), store=self.store)

    def fail(self, sid):
        """The started child's stage fails and it works the difficulty up to its critique and its
        normalization (a resource fault): the state a departure is attempted from."""
        store = self.store
        if self.state(sid).active_stage() is None:
            assert cli.cmd_next_stage(ns(session=sid), store=store).ok
        cli.cmd_record_result(ns(session=sid, status="failed", actual="boom"), store=store)
        cli.cmd_declare(ns(session=sid, expected="e", actual="a", mismatch="m"), store=store)
        cli.cmd_investigate(ns(session=sid, localized_expectation="le", localized_actual="la",
                               hypotheses=["h1", "h2"]), store=store)
        cli.cmd_critique(ns(session=sid, functional_ground="fg", replanning_task="rt",
                            cause_category="implementation_defect", machinery_induced="false",
                            mechanism="none", functional_place="verification",
                            failure_address="resource"), store=store)
        cli.cmd_normalize(ns(session=sid, factor="reproducible cause", level="note"), store=store)

    def replan(self, sid, *, plan=None):
        return cli.cmd_replan(ns(session=sid, plan=plan, breaks_condition=[], renegotiation_decision=None,
                                 renegotiated_by=None, renegotiation_note=None, renormalize=False,
                                 reason=None), store=self.store)


class LinkWorld(ChildDriver):
    """A parent session executing stage 1 of its own plan, and the spawns it makes for that stage."""

    def __init__(self, store, tmp_path, monkeypatch, venued, *, verify=SIMPLE_CHECK, negctl=SIMPLE_NEGCTL,
                 subplan=False, venues=False, review_rounds=0):
        venue = tmp_path / "repo"
        venue.mkdir()
        super().__init__(store, tmp_path, venue, verify=verify, negctl=negctl)
        self.mp, self.venued = monkeypatch, venued
        plans = tmp_path / "parent-plans"
        plans.mkdir()
        if venues:
            self.delivery.mkdir()
        text = _parent_plan_text(venued, venue, verify=verify, negctl=negctl,
                                 delivery=self.delivery if venues else None)
        replaced = text.replace(f"repo_root = {json.dumps(str(tmp_path))}", f"repo_root = {json.dumps(str(venue))}")
        assert replaced != text, "setup: the fixture's venue line was not found"
        (plans / "parent.toml").write_text(replaced, encoding="utf-8")
        _executing(store, PARENT, plans, plan="parent.toml")
        self.parent_task = store.load(PARENT).task_id
        if review_rounds:
            task_accumulator.add(self.parent_task, "review_rounds", review_rounds)
        if subplan:
            hold_subplan(store, PARENT)

    def spawn(self, kind="developer"):
        rc, env = _spawn(self.mp, self.tmp, self.venued, PARENT, stage_index=1, kind=kind)
        assert env is not None, f"setup: the spawn did not reach the launch (rc={rc})"
        return env

    def record(self, env):
        return _read_exported(env[HANDOFF_ENV])[3] if env.get(HANDOFF_ENV) else None

    def start_child(self, env) -> str:
        """The child engine session, started under the handoff the spawn exported (when it exported one)."""
        sid = env.get(OWN_ENV) or "lk-unlinked-child"
        if env.get(HANDOFF_ENV):
            self.mp.setenv(HANDOFF_ENV, env[HANDOFF_ENV])
        _start(self.store, sid)
        self.mp.delenv(HANDOFF_ENV, raising=False)
        return sid


@pytest.fixture
def world(store, tmp_path, monkeypatch, venued_fixtures_dir):
    return lambda **kw: LinkWorld(store, tmp_path, monkeypatch, venued_fixtures_dir, **kw)


def _autonomy(directive) -> dict:
    return (directive.data or {}).get("autonomy") or {}


def _approves_on_the_parent_norm(w, sid, plan, *, case, resubmit=False):
    """The child's plan self-approves on the parent's norm: the recorded refusal does not arise.
    With `resubmit` the session was already classified and planned by an earlier submission."""
    submitted = w.resubmit(sid, plan) if resubmit else w.submit(sid, plan)
    autonomy = _autonomy(submitted)
    assert autonomy.get("action") == "self_approve", (
        f"LINK: {case}: the child's plan is not routed to self-approval: "
        f"ok={submitted.ok} marker={submitted.marker} detail={(submitted.detail or '')[:600]} "
        f"reasons={autonomy.get('reasons')} data={json.dumps(submitted.data, default=str)[:1500]}")
    assert autonomy.get("basis") == "parent_norm"
    approved = w.approve_by_agent(sid)
    assert approved.ok, f"BEHAVIOUR: {case}: approve --by agent was refused: {approved.detail} {approved.data}"
    state = w.state(sid)
    assert state.approval.passed and state.approval.by == "agent"
    return state


def _child_counts_from_zero(w, sid):
    own = task_accumulator.get(w.state(sid).task_id)["per_axis_totals"]["review_rounds"]
    assert own == 0, f"BEHAVIOUR: the child's review-round count is {own}, the parent's, not its own"


# --- one function per recorded case -----------------------------------------------------------

def _delivers_and_closes_its_final_check(w, sid, *, case):
    """The child delivers its change into its own worktree (the parent's repository root, where the
    parent's final check runs, holds it only after the parent lands) and closes its final check."""
    assert not (w.venue / "mod.py").exists(), "setup: the parent's repository root already holds the change"
    (w.delivery / "mod.py").write_text("x = 1\n", encoding="utf-8")
    assert cli.cmd_partition(ns(session=sid, m1=False, m2=False, m3=False, m4=False, m3_severe=False,
                                m4_severe=False, unit=None), store=w.store).ok
    assert cli.cmd_next_stage(ns(session=sid), store=w.store).ok
    passed = cli.cmd_record_result(ns(session=sid, status="passed", actual="ok", control="reviewed: ok",
                                      observation=STAGE_OBSERVATIONS[0]), store=w.store)
    assert passed.ok, passed
    final = cli.cmd_verify_final(ns(session=sid), store=w.store)
    assert final.ok, f"BEHAVIOUR: {case}: the child's final check did not close at its delivery venue: {final.detail}"
    assert w.state(sid).node == Node.RESOLUTION.value


def _linked_child_with_venues(w, *, case, final_venue=None):
    """A plan-path child under a parent whose stage checks at `delivery` and whose final-time venue is
    `repo_root`: the child's own plan declares both venues and copies that final-time venue."""
    w = w(venues=True, verify="test -f mod.py", negctl="test -f other_mod.py")
    env = w.spawn()
    sid = w.start_child(env)
    record = w.record(env)
    assert record is not None, f"LINK: {case}: the spawn handed the child no norm handoff"
    norm = StageNorm.from_dict(record["norm"])
    assert norm.verify_venue_at_final == "repo_root", (
        f"setup: {case}: the handoff does not carry the parent's final-time venue")
    plan = w.child_plan(record, venues=True, final_venue=final_venue)
    state = _approves_on_the_parent_norm(w, sid, plan, case=case)
    assert (state.repo_root, state.delivery_worktree) == (str(w.venue), str(w.delivery)), (
        f"setup: {case}: the child's plan did not set the two venues")
    return w, sid


def case_c01(w):
    w, sid = _linked_child_with_venues(w, case="C01")
    _delivers_and_closes_its_final_check(w, sid, case="C01")


def _not_self_approvable(w, sid, plan, reason, *, case, what, first=False):
    """CONTROL: `plan` is routed to no self-approval and names `reason`, so the verdict a verbatim
    copy earns is the norm's and not an approval that anything would get."""
    submitted = w.submit(sid, plan) if first else w.resubmit(sid, plan)
    autonomy = _autonomy(submitted)
    assert autonomy.get("action") != "self_approve" and reason in (autonomy.get("reasons") or []), (
        f"CONTROL: {case}: {what} was not refused with {reason!r}: action={autonomy.get('action')} "
        f"reasons={autonomy.get('reasons')}")


def _plan_path_case(w, *, verify, negctl, rounds, case, controls=False, wrong_order=False):
    """A linked child plans for itself under a parent whose review-round counter stands at `rounds`
    and whose stage checks are `verify` and `negctl`, and its plan self-approves on the parent's norm
    with the counter its own (the counter half of the recorded cause). With `controls`, the check-text
    half is shown too: a changed copy of the verify text and of the negative-control text are refused
    first, so the verbatim copy that follows (checks no wildcard of the handoff could cover) is
    approved as the norm itself; with `wrong_order`, so is an order naming another digest."""
    w = w(verify=verify, negctl=negctl, review_rounds=rounds)
    env = w.spawn()
    sid = w.start_child(env)
    record = w.record(env)
    refused = []
    if controls:
        refused += [
            (w.child_plan(record, "changed-verify.toml", verify=f"{verify} && true", final=verify),
             gates.PARENT_NORM_UNRESOLVED_NOT_IN_HANDOFF, "a changed copy of the verify text"),
            (w.child_plan(record, "changed-negctl.toml", negctl=f"{negctl} && true"),
             gates.PARENT_NORM_UNRESOLVED_NOT_IN_HANDOFF, "a changed copy of the negative control"),
        ]
    if wrong_order:
        refused.append((w.child_plan({"norm_digest": "e" * 64}, "wrong-order.toml"),
                        gates.PARENT_NORM_DIGEST_MISMATCH, "a plan whose order names another norm"))
    for position, (plan, reason, what) in enumerate(refused):
        _not_self_approvable(w, sid, plan, reason, case=case, what=what, first=position == 0)
    state = _approves_on_the_parent_norm(w, sid, w.child_plan(record), case=case, resubmit=bool(refused))
    _child_counts_from_zero(w, sid)
    return w, env, sid, state


def case_c02(w):
    _plan_path_case(w, verify=VARIABLE_CHECK, negctl=VARIABLE_NEGCTL, rounds=26, case="C02",
                    controls=True)


def case_c05(w):
    w, env, sid, state = _plan_path_case(
        w, verify=VARIABLE_CHECK, negctl=VARIABLE_NEGCTL, rounds=78, case="C05", controls=True,
        wrong_order=True)
    grants = w.record(env)["grants"]
    assert any(g.get("path") == str(w.venue) and g.get("mode") == "write" for g in grants), (
        f"BEHAVIOUR: the handoff carries no write grant for the worktree the stage writes in: {grants}")


def case_c06(w):
    w, env, sid, state = _plan_path_case(
        w, verify=VARIABLE_CHECK, negctl=VARIABLE_NEGCTL, rounds=72, case="C06",
        controls=True)
    assert not [e for e in state.history if "present" in e.get("event", "")], (
        "BEHAVIOUR: the child's approval went through a presentation to a human")


def case_c11(w):
    _plan_path_case(w, verify=VARIABLE_CHECK, negctl=VARIABLE_NEGCTL, rounds=0, case="C11")


def case_c12(w):
    _plan_path_case(w, verify=SUBSTITUTION_CHECK, negctl=SUBSTITUTION_NEGCTL, rounds=0, case="C12")


def case_c13(w):
    _plan_path_case(w, verify=SHELL_CHECK, negctl=SHELL_NEGCTL, rounds=0, case="C13")


LEGS_DRIVEN: set[str] = set()


def _started_child_legs(driver, sid, record, case, *, plan_kwargs=None):
    """The two routes of a started child, the one the recorded refusal would arise on: its approval
    and its in-order departure with a plan of its own. It arises on neither. The case id is added
    to `LEGS_DRIVEN` once both ran, which `test_link_case` reads for a case with reachable = false."""
    state = driver.state(sid)
    reasons = CASES[case]["refusal_tokens"]
    assert norm_handoff.started_approved(state), (
        f"LINK: {case}: the child handed the approved sub-plan did not start executing")
    assert state.node == Node.EXECUTING.value and state.plan_path is None and len(state.stages) == 1
    refused = driver.approve_by_agent(sid)
    assert not refused.ok and refused.detail == norm_handoff.started_refusal(state, "approve")
    assert not any(r in (refused.detail or "") for r in reasons)
    assert not any(r in json.dumps(refused.data or {}) for r in reasons)
    _child_counts_from_zero(driver, sid)
    driver.fail(sid)
    departing = driver.replan(sid, plan=driver.child_plan(record, **(plan_kwargs or {})))
    assert not departing.ok
    assert not any(r in (departing.detail or "") for r in reasons)
    assert not any(r in json.dumps(departing.data or {}) for r in reasons)
    assert departing.marker != "REPLAN" and "norm_mismatch" not in (departing.data or {})
    assert driver.replan(sid).ok, "BEHAVIOUR: the way on the refusal names does not work"
    assert driver.state(sid).node == Node.VERIFYING.value
    LEGS_DRIVEN.add(case)


def _unreachable_case(w, case, *, rounds, plan_kwargs=None):
    """A child handed the user's approved sub-plan neither plans nor reviews: its start is the
    route in, its in-order departure the other. The recorded refusal arises on neither."""
    w = w(subplan=True, review_rounds=rounds)
    env = w.spawn()
    sid = w.start_child(env)
    _started_child_legs(w, sid, w.record(env), case, plan_kwargs=plan_kwargs)


def case_c03(w):
    return _unreachable_case(w, "C03", rounds=73)


def case_c07(w):
    return _unreachable_case(w, "C07", rounds=99)


def case_c08(w):
    return _unreachable_case(w, "C08", rounds=78,
                             plan_kwargs=dict(negctl="python3 -m pytest -q mod.py -k an_added_leg"))


def case_c10(w):
    return _unreachable_case(w, "C10", rounds=15)


def _dispatch_world(monkeypatch, tmp_path, venued, *, subplan=True):
    """A parent executing its stage 1, holding the user's approved sub-plan for it unless `subplan`
    is false (the child it spawns then plans for itself and holds a session of its own plan path)."""
    home, workdir = tmp_path / "home", tmp_path / "work"
    store = parent_at_executing_through_the_verbs(home, venued)
    if subplan:
        hold_subplan(store, reuse.PARENT)
    return home, workdir, store


def _start_dispatched(monkeypatch, home, workdir, spawned):
    """The child engine session of `spawned` (when it is linked) and the transcript a resume needs."""
    sid = spawned.env.get(OWN_ENV)
    if sid is None:
        return None, FileStateStore(reuse._state_dir(home))
    store = reuse._start_child_engine(monkeypatch, home, spawned)
    reuse._write_transcript(workdir, sid)
    return sid, store


def case_c04(resume, monkeypatch, tmp_path, venued):
    home, workdir, venue = _dispatch_world_with_stage_grants(monkeypatch, tmp_path, venued)
    hold_subplan(FileStateStore(reuse._state_dir(home)), reuse.PARENT)
    first = dispatch(monkeypatch, home, workdir)
    sid, child_store = _start_dispatched(monkeypatch, home, workdir, first.spawned)
    assert sid is not None and first.says_execute, "LINK: the first dispatch is not a linked start"
    second = dispatch(monkeypatch, home, workdir)
    assert second.spawned.option("--resume") == sid and second.says_execute, (
        f"BEHAVIOUR: the re-dispatch did not resume the started child: {second.spawned.session_args()}")
    state = child_store.load(sid)
    assert state.node == Node.EXECUTING.value and norm_handoff.started_approved(state)
    record = _read_exported(second.spawned.env[HANDOFF_ENV])[3]
    driver = ChildDriver(child_store, tmp_path, venue)
    _started_child_legs(driver, sid, record, "C04")
    after = child_store.load(sid)
    assert not [e for e in after.history if "review" in e.get("event", "")], (
        "BEHAVIOUR: the started child's departure ran a review")


def _add_dirs(spawned) -> list[str]:
    return [spawned.cmd[i + 1] for i, arg in enumerate(spawned.cmd) if arg == "--add-dir"]


def case_c09(resume, monkeypatch, tmp_path, venued):
    home, workdir, venue = _dispatch_world_with_stage_grants(monkeypatch, tmp_path, venued)
    developer = dispatch(monkeypatch, home, workdir)
    sid, _store = _start_dispatched(monkeypatch, home, workdir, developer.spawned)
    assert sid is not None, "LINK: the developer's dispatch did not start a linked child session"
    assert str(venue) in _add_dirs(developer.spawned), (
        f"setup: the developer's spawn does not carry the stage's add-dir: {_add_dirs(developer.spawned)}")
    review = dispatch(monkeypatch, home, workdir, kind="code-reviewer")
    reviewer = review.spawned.env.get(OWN_ENV)
    assert "--resume" not in review.spawned.cmd, (
        f"BEHAVIOUR: the reviewer resumes a session: {review.spawned.session_args()}")
    assert reviewer is not None and reviewer != sid, (
        f"BEHAVIOUR: the reviewer has no session of its own: developer={sid} reviewer={reviewer}")
    own_plans = [d for d in _add_dirs(review.spawned) if Path(d).parent.name == "own-plans"]
    assert [Path(d).name for d in own_plans] == [reviewer], (
        f"BEHAVIOUR: the reviewer's spawn carries the plan directory of {[Path(d).name for d in own_plans]}, "
        f"not only that of its own session {reviewer}")
    assert str(venue) in _add_dirs(review.spawned), (
        f"BEHAVIOUR: the reviewer's spawn does not carry the developer's venue {venue} as an add-dir: "
        f"{_add_dirs(review.spawned)}")
    developer_permissions = json.loads(developer.spawned.option("--settings"))["permissions"]
    assert f"Edit(/{venue}/**)" in developer_permissions["allow"], (
        "setup: the developer's settings do not allow writing the venue")
    permissions = json.loads(review.spawned.option("--settings"))["permissions"]
    assert f"Read(/{venue}/**)" in permissions["allow"], (
        f"BEHAVIOUR: the reviewer's settings do not allow reading the developer's venue: {permissions['allow']}")
    assert not [rule for rule in permissions["allow"]
                if rule.split("(")[0] in ("Edit", "Write", "MultiEdit", "NotebookEdit") and str(venue) in rule], (
        f"BEHAVIOUR: the reviewer's settings allow writing the developer's venue: {permissions['allow']}")
    assert f"Edit(/{venue}/**)" in permissions["deny"], (
        f"BEHAVIOUR: the reviewer's settings do not deny writing the developer's venue: {permissions.get('deny')}")


def _dispatch_world_with_stage_grants(monkeypatch, tmp_path, venued):
    """A parent executing stage 1 of a plan that gives the stage checks and so declares the write
    on its venue as a stage grant (no sub-plan block is held, so a child of it plans for itself)."""
    home, workdir = tmp_path / "home", tmp_path / "work"
    venue = tmp_path / "repo"
    venue.mkdir()
    plans = tmp_path / "parent-plans"
    plans.mkdir()
    text = _parent_plan_text(venued, venue, verify=SIMPLE_CHECK, negctl=SIMPLE_NEGCTL)
    (plans / "plan_two_stage.toml").write_text(
        text.replace(f"repo_root = {json.dumps(str(tmp_path))}", f"repo_root = {json.dumps(str(venue))}"),
        encoding="utf-8")
    parent_at_executing_through_the_verbs(home, plans)
    return home, workdir, venue


def _dispatch_world_with_plan_path_child(monkeypatch, tmp_path, venued):
    """The parent of `_dispatch_world_with_stage_grants`, its first developer dispatch, and the
    child engine session that planned for itself under that dispatch's handoff, was approved on
    the parent's norm and is about to start the stage."""
    home, workdir, venue = _dispatch_world_with_stage_grants(monkeypatch, tmp_path, venued)
    store = FileStateStore(reuse._state_dir(home))
    first = dispatch(monkeypatch, home, workdir)
    sid, child_store = _start_dispatched(monkeypatch, home, workdir, first.spawned)
    assert sid is not None and not first.says_execute, "LINK: the first dispatch is not a linked plan-path start"
    driver = ChildDriver(child_store, tmp_path, venue)
    record = _read_exported(first.spawned.env[HANDOFF_ENV])[3]
    monkeypatch.setenv(HANDOFF_ENV, first.spawned.env[HANDOFF_ENV])
    _approves_on_the_parent_norm(driver, sid, driver.child_plan(record), case="C14")
    monkeypatch.delenv(HANDOFF_ENV)
    assert cli.cmd_partition(ns(session=sid, m1=False, m2=False, m3=False, m4=False, m3_severe=False,
                                m4_severe=False, unit=None), store=child_store).ok
    return home, workdir, store, child_store, sid


def case_c14(resume, monkeypatch, tmp_path, venued):
    home, workdir, parent_store, child_store, sid = _dispatch_world_with_plan_path_child(
        monkeypatch, tmp_path, venued)
    uid = _escalate(child_store, sid)
    driver = ChildDriver(child_store, tmp_path, tmp_path / "repo")
    first_digest = child_store.load(sid).parent_link["norm_digest"]
    cli.cmd_normalize(ns(session=sid, factor="reproducible cause", level="note"), store=child_store)
    early = driver.replan(sid, plan=driver.child_plan({"norm_digest": first_digest}))
    assert not early.ok and "norm target parent" in " ".join((early.data or {}).get("blockers", [])), (
        "setup: a replan before the parent fixed its norm is not held back by the escalation")
    adopted = cli.cmd_adopt_escalation(ns(session=reuse.PARENT, child=sid), store=parent_store)
    assert adopted.action == "investigate", f"BEHAVIOUR: the parent did not adopt the child's escalation: {adopted}"
    cli.cmd_investigate(ns(session=reuse.PARENT, localized_expectation="le", localized_actual="la",
                           hypotheses=["h1", "h2"]), store=parent_store)
    critiqued = cli.cmd_critique(ns(
        session=reuse.PARENT, functional_ground="fg", replanning_task="rt", failure_address="normative",
        norm_targets=["stage:1"], cause_category="implementation_defect", machinery_induced="false",
        mechanism="none", functional_place="verification"), store=parent_store)
    assert critiqued.ok, critiqued
    cli.cmd_normalize(ns(session=reuse.PARENT, factor="a stage title that names no artifact", level="note"),
                      store=parent_store)
    plan_file = Path(parent_store.load(reuse.PARENT).plan_path)
    new_version = plan_file.with_name("parent-v2.toml")
    new_version.write_text(plan_file.read_text(encoding="utf-8").replace(
        'title = "Scaffold module"', 'title = "Scaffold module, as the parent now words it"'), encoding="utf-8")
    parent_replanned = cli.cmd_replan(ns(session=reuse.PARENT, plan=str(new_version), breaks_condition=[],
                                         renegotiation_decision=None, renegotiated_by=None,
                                         renegotiation_note=None, renormalize=False, reason=None,
                                         reopen=None), store=parent_store)
    assert parent_replanned.ok, f"setup: the parent's replan onto the new plan version: {parent_replanned}"
    assert parent_store.load(reuse.PARENT).plan_path == str(new_version), (
        "setup: the parent's replan did not install the new plan version")
    second = dispatch(monkeypatch, home, workdir)
    assert second.spawned.option("--resume") == sid, (
        f"BEHAVIOUR: the dispatch after the parent's new plan version did not resume the child that "
        f"escalated that norm: {second.spawned.session_args()}")
    record = _read_exported(second.spawned.env[HANDOFF_ENV])[3]
    assert record["norm_digest"] != first_digest, "setup: the parent's plan edit did not change the stage's norm"
    resumed = child_store.load(sid)
    assert resumed.parent_link["norm_digest"] == record["norm_digest"], (
        "BEHAVIOUR: the resumed child's link was not renewed to the parent's new norm")
    assert resumed.difficulty is not None and resumed.difficulty.uid == uid
    monkeypatch.setenv(HANDOFF_ENV, second.spawned.env[HANDOFF_ENV])
    replanned = driver.replan(sid, plan=driver.child_plan(record))
    assert _autonomy(replanned).get("action") == "self_approve" and _autonomy(replanned).get("basis") == "parent_norm", (
        f"BEHAVIOUR: the resumed child's replan on the parent's new norm is not self-approvable: "
        f"{replanned.detail} {replanned.data}")
    assert driver.approve_by_agent(sid).ok
    after = child_store.load(sid)
    assert after.difficulty is None and [d["uid"] for d in after.closed_difficulties] == [uid], (
        "BEHAVIOUR: the escalated difficulty was not closed by the replan on the new norm")
    assert after.approval.passed and after.approval.by == "agent"


WORLD_CASES = {"C01": case_c01, "C02": case_c02, "C03": case_c03, "C05": case_c05, "C06": case_c06,
               "C07": case_c07, "C08": case_c08, "C10": case_c10, "C11": case_c11, "C12": case_c12,
               "C13": case_c13}
DISPATCH_CASES = {"C04": case_c04, "C09": case_c09, "C14": case_c14}


CASE_FUNCTIONS = {**WORLD_CASES, **DISPATCH_CASES}
LINK_CASE_PARAMS = [pytest.param(cid, id=cid) for cid in sorted(CASE_FUNCTIONS)]


def test_every_fixture_id_has_a_case_test_and_every_case_test_a_fixture_id():
    collected = {p.id for p in LINK_CASE_PARAMS}
    assert collected == set(CASES), (
        f"fixture ids without a test: {sorted(set(CASES) - collected)}; "
        f"tests without a fixture id: {sorted(collected - set(CASES))}")


def test_every_fixture_entry_states_its_case():
    for entry in CASES.values():
        for field in ("state", "refusal", "cause", "expected"):
            assert entry.get(field), f"{entry['id']} has no {field}"
        assert isinstance(entry.get("reachable"), bool), entry["id"]
        assert bool(entry.get("refusal_tokens")) == (not entry["reachable"]), (
            f"{entry['id']}: refusal_tokens belong on a case with reachable = false, and on every one")


@pytest.mark.parametrize("case_id", LINK_CASE_PARAMS)
def test_link_case(case_id, world, resume_world, monkeypatch, tmp_path, venued_fixtures_dir):
    """The recorded case, run with the link on: its recorded refusal or stall does not arise."""
    entry = CASES[case_id]
    LEGS_DRIVEN.discard(case_id)
    if case_id in WORLD_CASES:
        WORLD_CASES[case_id](world)
    else:
        DISPATCH_CASES[case_id](resume_world, monkeypatch, tmp_path, venued_fixtures_dir)
    assert (case_id in LEGS_DRIVEN) == (not entry["reachable"]), (
        f"{case_id}: the fixture says reachable={entry['reachable']}, and the case "
        f"{'ran' if case_id in LEGS_DRIVEN else 'did not run'} the approval and departure legs of a started child")


def test_a_childs_plan_level_final_check_naming_repo_root_closes_at_its_delivery_venue(world):
    """C01's other half: the same child, whose plan-level `[[final_check]]` (not its stage check)
    names the parent's `repo_root`, closes it on the change in its own worktree."""
    w, sid = _linked_child_with_venues(world, case="C01-plan-level", final_venue="repo_root")
    assert w.state(sid).final_check[0].venue == "repo_root", "setup: the child's final check does not name repo_root"
    _delivers_and_closes_its_final_check(w, sid, case="C01-plan-level")


def test_dispatch_default_links_child(world, monkeypatch, tmp_path, venued_fixtures_dir):
    """A dispatch of a plan stage with the shipped config and no AGENTCTL_CHILD_LINKING links the
    child: the harness's own variable (conftest) is removed, so the config.md row decides. The
    spawn run is the argv `cmd_dispatch` handed its runner (the test's state root added, as its
    store is not the default one), not an argv the test builds."""
    monkeypatch.delenv(CHILD_CONTOUR_LINKING_ENV, raising=False)
    w = world()
    argvs = []

    def runner(argv, cwd=None):
        argvs.append(list(argv))
        return RunResult(0, stdout="", stderr="")

    dispatched = cli.cmd_dispatch(ns(session=PARENT, budget="medium", complexity="medium", dry_run=False),
                                  store=w.store, runner=runner)
    assert argvs, f"setup: the dispatch ran no spawn: {dispatched.detail}"
    assert argvs[0][1].endswith("spawn-specialist.py"), f"setup: the dispatch's command is not the spawn: {argvs[0][:2]}"
    mp = monkeypatch
    mp.setattr(SPAWN.shutil, "which", lambda *a, **k: "/usr/bin/claude")

    def launch(cmd, env=None, **kw):
        raise _Launched(dict(env or {}))

    mp.setattr(SPAWN.proc_tree, "launch_supervised", launch)
    with pytest.raises(_Launched) as launched:
        SPAWN.main([*argvs[0][2:], "--state-root", str(w.store.root)])
    env = launched.value.env
    assert env.get(HANDOFF_ENV) and env.get(OWN_ENV), (
        "LINK: a dispatch with the shipped config and no variable did not link the child")
