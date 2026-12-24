"""Agreement and divergence gate: the engine holds a substantive root session to what the user
agreed as the order, and the agreement rests on an answer the agent cannot write.

Claims, each pinned in the direction that could fail:

* classify arms the gate from the environment it can observe (an interactive claude host with
  the answer hook registered, a root session, no headless channel) and records WHY otherwise;
  an explicit `--host` or a caller-supplied recursion depth changes neither;
* `order-agree` records an agreement only on a user answer in the session's answer ledger that
  chose the option marked for the presented understanding, given after that presentation was
  delivered — no flag, no `--by`, no transcript read substitutes; with no such answer it refuses
  and records nothing;
* submit-plan, approve, replan and the essence / replan_diff presentations refuse a session
  with no agreement, a plan whose understanding differs from the agreed one in a named part, and
  an open challenge;
* a reviewer's blocking `understanding:` concern — with or without a `C<n>:` marker, and even
  when a post-pass downgrade keeps it out of the plan review's ledger — is taken up as a
  challenge keyed by its ledger id, stops holding the plan review, and is closed only by the
  user's `order-challenge-dismiss` answer or a new agreement; a re-raise of a challenge already
  in force opens nothing;
* a root session that skipped the gate for a reason it can report (host, hook, channel) cannot
  present its essence without the `[order-exempt: <reason>]` line; a child, an armed session
  and one with no recorded reason are never asked;
* every assignment of `plan_path` in the engine sits behind the gate or carries a stated reason.

A test earns trust only when it goes red on a real mutation: `order_agreement_mutants` plants
thirteen defects against this file and one `test_*_is_killed` case per defect re-runs this file under it, asserting
pytest exit 1 and the intended test among the failures. Calls into code a mutant replaces go
through their module (`gates.`, `cli.`), never a by-name import.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import time
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentctl import answer_ledger, checkrun, cli, delivery, delivery_channel, gates, grounding, runtime_host
from agentctl.state import (
    CHALLENGE_DISMISSED,
    CONCERN_OPEN,
    GateRecord,
    CHALLENGE_OPEN,
    CHALLENGE_REAGREED,
    ORDER_AGREEMENT_ANCHOR_CONFIRMED,
    ORDER_AGREEMENT_ANCHOR_STAMP,
    ORDER_EXEMPT_CHANNEL,
    ORDER_EXEMPT_HOOK,
    ORDER_EXEMPT_HOST,
    ORDER_EXEMPT_LINKED,
    ORDER_EXEMPT_SPAWNED,
    PLAN_PRESENTATION_KIND_ORDER,
    order_agree_marker,
    order_dismiss_marker,
)
from agentctl.store import FileStateStore
from conftest import declare_venue
from lib import config_root, hook_wiring, opencode_events
from order_agreement_mutants import ENV, MUTANTS, apply_active_mutant
from order_agreement_mutation_control import KILLERS as _KILLERS
from plan_site_fixture import GROUNDED_SOURCE
from test_meta_order import _COVERAGE, _FINAL_CHECK, _PLAN
from test_order_phase import (
    BUDGET, RENDERING, SIDES, _LINES, _delivered_transcript, _draft, _present, _review, _submit, run_hook,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts"
SESSION = "ord"
STATE_FILE_NAME = f"{SESSION}.json"
HOOK_PATH = SCRIPTS / "hook-ask-answer-record.py"
RESTART_HINT = "register it with scripts/install-reminder-hooks.sh and restart the session"


@pytest.fixture(autouse=True)
def _planted_mutant(monkeypatch):
    apply_active_mutant(monkeypatch)


def _sample_stage_runner(venue, run):
    """Keep the two advisory failures in _PLAN without starting pytest in an empty venue."""
    prefix = f"cd {shlex.quote(str(venue))} && "
    configs = {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "tox.ini", "setup.cfg"}

    def observe(argv):
        if argv == ["bash", "-c", prefix + "false"]:
            return checkrun.RunResult(1)
        if argv == ["bash", "-c", prefix + "pytest -q"] and not any(
            p.suffix == ".py" or p.name in configs or p.is_symlink() for p in venue.rglob("*")
        ):
            return checkrun.RunResult(5, "no tests ran\n")
        return run(argv)

    return observe


@pytest.fixture(autouse=True)
def _empty_stage_observations(tmp_path, monkeypatch):
    # Injecting a runner at cmd_submit_plan would also replace the plan advisor.
    default = checkrun._default_runner
    monkeypatch.setattr(checkrun, "_default_runner", lambda timeout_s: _sample_stage_runner(tmp_path, default(timeout_s)))


def test_sample_stage_runner_only_models_the_empty_plan_venue(tmp_path):
    venue = tmp_path / "empty venue"
    venue.mkdir()
    prefix = ["bash", "-c"]
    check = prefix + [f"cd {shlex.quote(str(venue))} && pytest -q"]
    observe = _sample_stage_runner(venue, lambda argv: checkrun.RunResult(17, argv[-1]))
    assert observe(check).returncode == 5
    assert observe(prefix + [f"cd {shlex.quote(str(venue))} && false"]).returncode == 1
    assert observe(prefix + ["pytest -q"]).returncode == 17
    assert observe(prefix + [check[-1] + " -x"]).returncode == 17
    assert observe(prefix + [f"cd {shlex.quote(str(tmp_path))} && pytest -q"]).returncode == 17
    for name in ("test_sample.py", "conftest.py", "pyproject.toml", ".pytest.ini"):
        path = venue / name
        path.touch()
        assert observe(check).returncode == 17
        path.unlink()
    (venue / "linked").symlink_to(tmp_path / "elsewhere")
    assert observe(check).returncode == 17


def ns(**kw) -> Namespace:
    return Namespace(**kw)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("CLAUDE_AGENT_HOME", raising=False)
    monkeypatch.delenv("AGENT_RECURSION_DEPTH", raising=False)
    # _PLAN cites one real regularity. Exercise the normal reader and resolver
    # with that source without depending on every unrelated global leaf.
    leaves = tmp_path / "leaves"
    rel = Path("regularities") / (GROUNDED_SOURCE.removeprefix("regularity:") + ".md")
    (leaves / rel).parent.mkdir(parents=True)
    (leaves / rel).write_bytes((grounding.engine_leaves_root() / rel).read_bytes())
    monkeypatch.setattr(grounding, "engine_leaves_root", lambda: leaves)
    return tmp_path


def test_sample_plan_source_resolves_in_the_agreement_fixture(home):
    corpus = grounding.load_ground_corpus(grounding.engine_leaves_root())
    assert len(corpus.items) == 1
    assert grounding.source_problems(GROUNDED_SOURCE, corpus) == []


@pytest.fixture
def ostore(home):
    return FileStateStore(home / "agentctl" / "state")


def _wire_answer_hook(monkeypatch, *, wired: bool = True) -> None:
    real = hook_wiring.probe

    def probe(basename, root=None):
        if basename == gates.ANSWER_HOOK_BASENAME:
            return hook_wiring.Wiring(
                basename=basename, root=Path("/nonexistent"),
                status=hook_wiring.WIRED if wired else hook_wiring.ABSENT)
        return real(basename, root)

    monkeypatch.setattr(hook_wiring, "probe", probe)


@pytest.fixture
def armed_env(monkeypatch):
    """What classify observes for an interactive claude root: the host, the registered answer
    hook, no headless delivery channel. Patched below the helpers the mutants replace."""
    monkeypatch.setattr(runtime_host, "detect_host", lambda: runtime_host.HOST_CLAUDE)
    _wire_answer_hook(monkeypatch)
    monkeypatch.setattr(delivery_channel, "load_command", lambda: None)


def _classify(store, *, session=SESSION, **flags):
    args = dict(session=session, chat=False, changed_lines=200, files=5, wall_clock_min=60,
                tracker_key=None, architectural=True, external_effect=False,
                new_dependency=False, public_api_change=False, host="claude")
    args.update(flags)
    return cli.cmd_classify(ns(**args), store=store)


def _start(store, *, session=SESSION, **kw):
    cli.cmd_start(ns(session=session, task="od", goal="g", done_criterion="dc",
                     criterion_type="measurable", recursion_depth=kw.get("recursion_depth", 0)),
                  store=store)


def _state_file(home: Path) -> Path:
    return home / "agentctl" / "state" / STATE_FILE_NAME


def _hook_module():
    spec = importlib.util.spec_from_file_location("hook_ask_answer_record", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(module)
    return module


def _user_answers(marker: str, *, choose_marked: bool = True, at: float | None = None,
                  session: str = SESSION, other: str = "No, that is not what I ordered") -> int:
    """The user's answer to an ask offering `marker` beside an unmarked option, recorded by the
    real hook function. Returns how many ledgers got the row."""
    question = "Is this the order you gave?"
    marked = f"Yes, agreed {marker}"
    payload = {
        "tool_name": "AskUserQuestion", "session_id": session,
        "tool_input": {"questions": [{"question": question,
                                      "options": [{"label": marked}, {"label": other}]}]},
        "tool_response": {"answers": {question: marked if choose_marked else other}},
    }
    return _hook_module().record(payload, now=time.time() + 1 if at is None else at)


def _confirm_delivery(store, session=SESSION):
    d = cli.cmd_confirm_delivery(
        ns(session=session, kind="order", by="fedor", note="hook is not installed here",
           escape_reason=delivery.DELIVERY_ESCAPE_REASONS[0]), store=store)
    assert d.ok, d.detail


def _agree(store, *, note: str = ""):
    return cli.cmd_order_agree(ns(session=SESSION, note=note), store=store)


def _presented(store, tmp_path: Path, **draft_kw) -> Path:
    """An armed, classified session with a submitted, reviewed and presented order draft whose
    delivery is confirmed: everything but the user's answer."""
    _start(store)
    assert _classify(store).ok
    path = _draft(tmp_path, **draft_kw)
    assert _submit(store, path).ok
    assert _review(store).ok
    assert _present(store, tmp_path).ok
    _confirm_delivery(store)
    return path


def _marker_of(path: Path) -> str:
    from agentctl.plan import load_order_draft, understanding_digest
    return order_agree_marker(understanding_digest(load_order_draft(path)[0]))


def _agreed(store, home: Path, tmp_path: Path, **draft_kw) -> Path:
    path = _presented(store, tmp_path, **draft_kw)
    assert _user_answers(_marker_of(path)) == 1
    d = _agree(store)
    assert d.ok, d.detail
    return path


_EXECUTOR_STAGE_LINES = ("means = ", "method = ", "procedure = ", "conditions = ")


def _describe_stage(text: str) -> str:
    """`text` with its stage in the description form of a two-sided order: the executor's means,
    method, procedure and conditions are left out and the place the stage serves is stated."""
    kept = [line for line in text.splitlines()
            if not line.startswith(_EXECUTOR_STAGE_LINES)]
    at = kept.index('executor = "in_thread"')
    kept[at + 1:at + 1] = ['place = "the seam the agreement gate holds"', "binding_conditions = []"]
    return "\n".join(kept) + "\n"


def _plan(tmp_path: Path, *, replace=None, name="plan.toml", describe=True) -> str:
    """A submittable plan whose order carries the draft's understanding (or `replace`d lines).
    The order is two-sided, so its stage is a description and the coverage names the check A1
    of the customer side beside the requirements. `describe=False` leaves the stage in the old
    form (the means, method, procedure and conditions of the executor beside the product): the
    plan a session approved before the two-sided order took the stage form from the order."""
    lines = {k: v for k, v in {**_LINES, **(replace or {})}.items() if k != "planning_estimate"}
    coverage = "".join(
        f"{k} = {json.dumps(v)}\n"
        for k, v in {**_COVERAGE, "A1": ["stage 1 verify_command"]}.items())
    order = ("[meta.order]\n" + "\n".join(lines.values()) + "\n" + SIDES + BUDGET
             + "\n[meta.order.coverage]\n" + coverage + "\n")
    text = (_describe_stage(_PLAN) if describe else _PLAN).format(
        goal=json.dumps("g"), done_criterion=json.dumps("d"),
        weight_class='weight_class = "substantive"\n', order=order, final_check=_FINAL_CHECK)
    path = tmp_path / name
    path.write_text(declare_venue(text, tmp_path), encoding="utf-8")
    return str(path)


DIVERGED = {"difficulty": 'difficulty = "a release takes a week of hand-work"'}


def _plan_ready(store, home: Path, tmp_path: Path) -> str:
    _agreed(store, home, tmp_path)
    plan = _plan(tmp_path)
    assert cli.cmd_plan(ns(session=SESSION), store=store).ok
    d = cli.cmd_submit_plan(ns(session=SESSION, plan=plan), store=store)
    assert d.ok, (d.detail, d.data)
    return plan


def _blockers(d) -> str:
    return " | ".join(d.data.get("blockers", []))


# --- arming at classify --------------------------------------------------------


def test_classify_arms_a_root_claude_session_with_the_hook(ostore, armed_env):
    _start(ostore)
    d = _classify(ostore)

    state = ostore.load(SESSION)
    assert d.ok and state.order_agreement_armed is True and state.order_agreement_exemption == ""
    assert "order_agreement_exemption" not in d.data


def _opencode_host(monkeypatch, *, bridge: bool) -> None:
    """An interactive opencode root: the answer hook is the Core parity row the gate bridge runs."""
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", runtime_host.HOST_OPENCODE)
    monkeypatch.setattr(runtime_host, "detect_host", lambda: runtime_host.HOST_OPENCODE)
    _wire_answer_hook(monkeypatch, wired=False)
    if bridge:
        monkeypatch.setenv(opencode_events.GATE_BRIDGE_ENV, "/opt/opencode-gate-bridge.py")
    else:
        monkeypatch.delenv(opencode_events.GATE_BRIDGE_ENV, raising=False)


def test_classify_arms_a_root_opencode_session_behind_the_gate_bridge(ostore, armed_env, monkeypatch):
    _opencode_host(monkeypatch, bridge=True)
    _start(ostore)

    d = _classify(ostore, host=runtime_host.HOST_OPENCODE)

    state = ostore.load(SESSION)
    assert d.ok, d.detail
    assert state.order_agreement_armed is True and state.order_agreement_exemption == ""


def test_classify_exempts_an_opencode_session_without_the_gate_bridge(ostore, armed_env, monkeypatch):
    _opencode_host(monkeypatch, bridge=False)
    _start(ostore)

    d = _classify(ostore, host=runtime_host.HOST_OPENCODE)

    state = ostore.load(SESSION)
    assert d.ok, d.detail
    assert state.order_agreement_armed is False and state.order_agreement_exemption == ORDER_EXEMPT_HOOK


def _exempt_host(mp, tmp):
    mp.setattr(runtime_host, "detect_host", lambda: None)


def _exempt_hook(mp, tmp):
    _wire_answer_hook(mp, wired=False)


def _exempt_spawned(mp, tmp):
    mp.setenv("AGENT_RECURSION_DEPTH", "1")


def _exempt_channel(mp, tmp):
    mp.setattr(delivery_channel, "load_command", lambda: "deliver --somewhere")


@pytest.mark.parametrize("reason, plant", [
    (ORDER_EXEMPT_HOST, _exempt_host),
    (ORDER_EXEMPT_HOOK, _exempt_hook),
    (ORDER_EXEMPT_SPAWNED, _exempt_spawned),
    (ORDER_EXEMPT_CHANNEL, _exempt_channel),
])
def test_classify_exempts_with_a_reason(ostore, armed_env, monkeypatch, tmp_path, reason, plant):
    plant(monkeypatch, tmp_path)
    _start(ostore)

    d = _classify(ostore)

    state = ostore.load(SESSION)
    assert state.order_agreement_armed is False and state.order_agreement_exemption == reason
    assert d.data["order_agreement_exemption"] == reason and reason in d.detail
    assert cli.cmd_status(ns(session=SESSION), store=ostore).data["order_agreement_exemption"] == reason


def test_classify_exempts_a_linked_child(ostore, armed_env):
    _start(ostore)
    state = ostore.load(SESSION)
    state.parent_link = {"parent_session": "p", "stage_index": 1, "depth": 1, "norm_digest": "x"}
    ostore.save(state)

    _classify(ostore)

    assert ostore.load(SESSION).order_agreement_exemption == ORDER_EXEMPT_LINKED


def test_classify_does_not_arm_on_an_explicit_host_flag(ostore, armed_env, monkeypatch):
    monkeypatch.setattr(runtime_host, "detect_host", lambda: None)
    _start(ostore)

    _classify(ostore, host="claude")

    state = ostore.load(SESSION)
    assert state.order_agreement_armed is False and state.order_agreement_exemption == ORDER_EXEMPT_HOST


def test_classify_arms_despite_a_recursion_depth_flag(ostore, armed_env):
    _start(ostore, recursion_depth=3)

    _classify(ostore)

    state = ostore.load(SESSION)
    assert state.recursion_depth == 3 and state.order_agreement_armed is True


def test_classify_arms_only_a_substantive_session(ostore, armed_env):
    _start(ostore)

    _classify(ostore, changed_lines=3, files=1, wall_clock_min=1, architectural=False)

    state = ostore.load(SESSION)
    assert state.weight_class != "substantive"
    assert state.order_agreement_armed is False and state.order_agreement_exemption == ""


def test_an_unarmed_session_is_not_held_to_the_gate(ostore, armed_env, monkeypatch, tmp_path):
    monkeypatch.setattr(runtime_host, "detect_host", lambda: None)
    _start(ostore)
    _classify(ostore)
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok

    d = cli.cmd_submit_plan(ns(session=SESSION, plan=_plan(tmp_path)), store=ostore)

    assert d.ok, (d.detail, d.data)
    assert ostore.load(SESSION).order_agreement is None


# --- order-agree: the answer is the evidence --------------------------------------


def test_order_agree_refuses_without_a_recorded_answer(ostore, home, armed_env, tmp_path):
    _presented(ostore, tmp_path)

    d = _agree(ostore)

    assert d.ok is False and "needs the user's own answer" in d.detail
    assert RESTART_HINT in d.detail
    assert ostore.load(SESSION).order_agreement is None


def test_order_agree_refuses_an_answer_that_declined(ostore, home, armed_env, tmp_path):
    path = _presented(ostore, tmp_path)
    _user_answers(_marker_of(path), choose_marked=False)

    d = _agree(ostore)

    assert d.ok is False and "needs the user's own answer" in d.detail
    assert RESTART_HINT not in d.detail
    assert ostore.load(SESSION).order_agreement is None


def test_the_restart_hint_names_a_missing_ledger_file(ostore, home, armed_env, tmp_path):
    _presented(ostore, tmp_path)
    assert not answer_ledger.ledger_path_for(_state_file(home)).exists()

    d = _agree(ostore)

    assert "needs the user's own answer" in d.detail and RESTART_HINT in d.detail


def test_the_restart_hint_names_a_ledger_holding_only_answers_before_the_presentation(
        ostore, home, armed_env, tmp_path):
    path = _presented(ostore, tmp_path)
    stamp = delivery.read_stamp(_state_file(home))
    _user_answers(_marker_of(path), at=stamp.verified_ts - 60)
    assert answer_ledger.ledger_path_for(_state_file(home)).exists()

    d = _agree(ostore)

    assert "needs the user's own answer" in d.detail and RESTART_HINT in d.detail
    assert ostore.load(SESSION).order_agreement is None


def test_order_agree_refuses_an_answer_for_another_understanding(ostore, home, armed_env, tmp_path):
    _presented(ostore, tmp_path)
    _user_answers(order_agree_marker("f" * 64))

    assert _agree(ostore).ok is False
    assert ostore.load(SESSION).order_agreement is None


def test_order_agree_refuses_an_answer_given_before_the_delivery(ostore, home, armed_env, tmp_path):
    path = _presented(ostore, tmp_path)
    stamp = delivery.read_stamp(_state_file(home))
    _user_answers(_marker_of(path), at=stamp.verified_ts - 60)

    assert _agree(ostore).ok is False
    assert ostore.load(SESSION).order_agreement is None


def test_order_agree_takes_no_by_flag_and_no_escape():
    from agentctl import cli as engine
    parser = engine.build_parser() if hasattr(engine, "build_parser") else None
    if parser is None:
        pytest.skip("no parser factory")
    with pytest.raises(SystemExit):
        parser.parse_args(["order-agree", "--session", "s", "--by", "agent"])


def test_order_agree_records_the_agreement_on_a_confirmed_anchor(ostore, home, armed_env, tmp_path):
    path = _presented(ostore, tmp_path)
    _user_answers(_marker_of(path))

    d = _agree(ostore, note="as I said")

    state = ostore.load(SESSION)
    agreement = state.order_agreement
    assert d.ok, d.detail
    assert agreement.anchor == ORDER_AGREEMENT_ANCHOR_CONFIRMED and agreement.note == "as I said"
    assert agreement.draft_path == str(path) and agreement.parts
    assert state.order_agreement_history == [agreement]
    status = cli.cmd_status(ns(session=SESSION), store=ostore).data["order_agreement"]
    assert status["anchor"] == ORDER_AGREEMENT_ANCHOR_CONFIRMED
    assert status["understanding_sha256"] == agreement.understanding_sha256


def test_order_agree_anchors_on_a_hook_stamp(ostore, home, armed_env, tmp_path):
    _start(ostore)
    _classify(ostore)
    path = _draft(tmp_path)
    assert _submit(ostore, path).ok and _review(ostore).ok and _present(ostore, tmp_path).ok
    receipt = gates._plan_presentation_for(ostore.load(SESSION), PLAN_PRESENTATION_KIND_ORDER)
    transcript = _delivered_transcript(home, receipt.rendering_text)
    ask = {
        "tool_name": "AskUserQuestion", "session_id": SESSION, "transcript_path": str(transcript),
        "tool_input": {"questions": [{"question": "q", "options": [
            {"label": f"Yes {_marker_of(path)}"}, {"label": "No"}]}]},
    }
    assert run_hook(ask, home).returncode == 0
    stamp = delivery.read_stamp(_state_file(home))
    assert stamp is not None and stamp.source == delivery.SOURCE_HOOK
    _user_answers(_marker_of(path), at=stamp.verified_ts + 1)

    d = _agree(ostore)

    assert d.ok, d.detail
    assert ostore.load(SESSION).order_agreement.anchor == ORDER_AGREEMENT_ANCHOR_STAMP


def test_repeat_confirm_and_agree_do_not_move_answer_boundary_or_duplicate_arming(
        ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    state = ostore.load(SESSION)
    anchor = delivery.read_stamp(_state_file(home), kind="order")
    _confirm_delivery(ostore)
    assert delivery.read_stamp(_state_file(home), kind="order") == anchor
    result = _agree(ostore)
    assert result.ok and result.data["replayed"]
    assert ostore.load(SESSION).to_dict() == state.to_dict()


def test_marked_order_ask_requires_current_rendering_before_user_answers(
        ostore, home, armed_env, tmp_path):
    from test_plan_delivery_gate_presentation import _is_deny
    path = _presented(ostore, tmp_path)
    ask = {"tool_name": "AskUserQuestion", "session_id": SESSION,
           "tool_input": {"questions": [{"question": "q", "options": [
               {"label": f"Yes {_marker_of(path)}"}, {"label": "No"}]}]}}
    assert not _is_deny(run_hook(ask, home))
    assert _present(ostore, tmp_path).ok  # identical bytes, new presentation
    assert _is_deny(run_hook(ask, home))
    assert not _agree(ostore).ok


def test_order_agree_refuses_a_stamp_of_another_rendering(ostore, home, armed_env, tmp_path):
    path = _presented(ostore, tmp_path)
    assert _present(ostore, tmp_path, text=RENDERING + "\nAnd one more sentence.\n").ok
    _user_answers(_marker_of(path))

    d = _agree(ostore)

    assert d.ok is False and "another rendering" in d.detail
    assert ostore.load(SESSION).order_agreement is None


def test_order_agree_refuses_without_a_standing_review(ostore, home, armed_env, tmp_path):
    path = _presented(ostore, tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("hand-work", "toil"), encoding="utf-8")
    assert _submit(ostore, path).ok
    _user_answers(_marker_of(path))

    d = _agree(ostore)

    assert d.ok is False and "no order review is bound" in d.detail


def test_order_agree_refuses_without_a_presentation(ostore, home, armed_env, tmp_path):
    _start(ostore)
    _classify(ostore)
    path = _draft(tmp_path)
    assert _submit(ostore, path).ok and _review(ostore).ok

    d = _agree(ostore)

    assert d.ok is False and "no order presentation" in d.detail


def test_agreement_follows_a_changed_understanding_and_closes_open_challenges(
        ostore, home, armed_env, tmp_path):
    path = _agreed(ostore, home, tmp_path)
    state = ostore.load(SESSION)
    first = state.order_agreement
    challenge_id = _challenge(ostore, tmp_path, state)
    path.write_text(path.read_text(encoding="utf-8").replace("hand-work", "toil"), encoding="utf-8")
    assert _submit(ostore, path).ok and _review(ostore).ok and _present(ostore, tmp_path).ok
    _confirm_delivery(ostore)
    _user_answers(_marker_of(path), at=time.time() + 5)

    d = _agree(ostore)

    state = ostore.load(SESSION)
    assert d.ok, d.detail
    assert state.order_agreement.understanding_sha256 != first.understanding_sha256
    assert [a.understanding_sha256 for a in state.order_agreement_history] == [
        first.understanding_sha256, state.order_agreement.understanding_sha256]
    assert {c.id: c.status for c in state.order_challenges}[challenge_id] == CHALLENGE_REAGREED


# --- the gate at each act -------------------------------------------------------------


def test_submit_plan_refuses_a_session_without_an_agreement(ostore, home, armed_env, tmp_path):
    _start(ostore)
    _classify(ostore)
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok

    d = cli.cmd_submit_plan(ns(session=SESSION, plan=_plan(tmp_path)), store=ostore)

    assert d.ok is False and "no agreed order understanding" in _blockers(d)
    assert ostore.load(SESSION).plan_path in (None, "")


def test_submit_plan_accepts_the_agreed_understanding(ostore, home, armed_env, tmp_path):
    _plan_ready(ostore, home, tmp_path)

    assert ostore.load(SESSION).plan_path


def test_submit_plan_refuses_a_diverging_understanding(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok

    d = cli.cmd_submit_plan(ns(session=SESSION, plan=_plan(tmp_path, replace=DIVERGED)), store=ostore)

    assert d.ok is False and "diverges from the agreed" in _blockers(d)
    assert ostore.load(SESSION).plan_path in (None, "")


def test_approve_refuses_a_plan_that_diverged_after_submission(ostore, home, armed_env, tmp_path):
    plan = _plan_ready(ostore, home, tmp_path)
    Path(plan).write_text(_plan_text(tmp_path, DIVERGED), encoding="utf-8")

    d = cli.cmd_approve(ns(session=SESSION, by="user"), store=ostore)

    assert d.ok is False and "diverges from the agreed" in _blockers(d)
    assert ostore.load(SESSION).node != "APPROVED"


def _plan_text(tmp_path: Path, replace) -> str:
    return Path(_plan(tmp_path, replace=replace, name="scratch.toml")).read_text(encoding="utf-8")


def test_replan_refuses_a_diverging_proposal(ostore, home, armed_env, tmp_path):
    _plan_ready(ostore, home, tmp_path)
    proposal = _plan(tmp_path, replace=DIVERGED, name="proposal.toml")

    d = cli.cmd_replan(ns(session=SESSION, plan=proposal), store=ostore)

    assert d.ok is False and "diverges from the agreed" in _blockers(d)
    assert ostore.load(SESSION).plan_path != proposal


_OLD_FORM_REFUSAL = ("is a stage description and carries no means, method, procedure, conditions",
                     "belong to the executor's sub-plan record")


def _stage_form_refusal(d) -> str:
    """The refusal of an old-form stage on a two-sided order, with the way out the message gives:
    which parts the stage must not carry and where they go instead."""
    assert d.ok is False and d.action == "fix_plan", (d.action, d.detail)
    problems = " | ".join(d.data["problems"])
    for part in _OLD_FORM_REFUSAL:
        assert part in problems, problems
    assert "states no place (`place`)" in problems, problems
    return problems


def test_submit_plan_refuses_an_old_form_stage_on_an_agreed_two_sided_order(
        ostore, home, armed_env, tmp_path):
    """A plan written before the order chose the stage form, put in again against the agreed
    two-sided order: refused at submission, and the session stays at planning."""
    _agreed(ostore, home, tmp_path)
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok

    d = cli.cmd_submit_plan(ns(session=SESSION, plan=_plan(tmp_path, describe=False)), store=ostore)

    _stage_form_refusal(d)
    state = ostore.load(SESSION)
    assert state.plan_verified is False and state.node == "PLANNING"


def test_replan_refuses_an_old_form_stage_on_a_two_sided_order(ostore, home, armed_env, tmp_path):
    """The next replan of a session whose plan carries the two-sided order does not carry the old
    form over: its stages are described, whatever the form the approved plan had."""
    plan = _plan_ready(ostore, home, tmp_path)
    proposal = _plan(tmp_path, describe=False, name="proposal.toml")

    d = cli.cmd_replan(ns(session=SESSION, plan=proposal), store=ostore)

    assert d.detail.startswith("replan blocked"), d.detail
    _stage_form_refusal(d)
    assert ostore.load(SESSION).plan_path == plan


def test_replan_of_an_old_form_plan_with_described_stages_is_accepted_and_carries_passed(
        ostore, home, armed_env, tmp_path, monkeypatch):
    """The way out the refusal names, taken: the session holds a plan in the old form, submitted
    and approved before the order chose the stage form (the engine before this change); the
    replan describes the same stage and is accepted once it has the plan review a change of
    that tier owes (without it the replan is blocked), and the stage already PASSED keeps its
    outcome instead of being re-run. The approved snapshot the replan is compared against holds
    the old-form bytes."""
    from agentctl import submission
    from agentctl.state import StageStatus

    _agreed(ostore, home, tmp_path)
    plan = _plan(tmp_path, describe=False)
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok
    with monkeypatch.context() as before_the_change:
        before_the_change.setattr(submission, "_stage_description_violations", lambda *a, **k: [])
        submitted = cli.cmd_submit_plan(ns(session=SESSION, plan=plan), store=ostore)
        assert submitted.ok, (submitted.detail, submitted.data)
        cli.cmd_order_raise(ns(session=SESSION, id="O1", element="the release is one command"),
                            store=ostore)
        cli.cmd_order_dispose(ns(session=SESSION, id="O1", as_="covered", stage=1, reason="",
                                 plan=plan), store=ostore)
        assert _plan_review(ostore, "pass", plan_digest=_file_sha256(plan)).ok
        approved = cli.cmd_approve(ns(session=SESSION, by="user"), store=ostore)
    assert approved.ok, (approved.detail, approved.data.get("blockers"))
    state = ostore.load(SESSION)
    assert state.node == "APPROVED" and state.plan_path == plan, "the old-form plan is the approved one"
    assert "means" in Path(state.plan_snapshot_path).read_text(encoding="utf-8"), \
        "the approved snapshot holds the old form"
    state.stage(1).outcome.status = StageStatus.PASSED.value
    state.stage(1).outcome.actual = "done before the order chose the form"
    ostore.save(state)
    proposal = _plan(tmp_path, name="proposal.toml")
    cli.cmd_order_dispose(ns(session=SESSION, id="O1", as_="covered", stage=1, reason="",
                             plan=proposal), store=ostore)

    monkeypatch.setenv("AGENTCTL_PLAN_REVIEW", "1")
    unreviewed = cli.cmd_replan(ns(session=SESSION, plan=proposal), store=ostore)
    assert not unreviewed.ok and "needs a thinker review" in unreviewed.detail, \
        "putting the stage into the description form moves its interface, so the replan owes a review"
    assert "thinker review is stale" in " ".join(unreviewed.data["blockers"])
    assert ostore.load(SESSION).plan_path == plan
    reviewed = cli.cmd_plan_review(
        ns(session=SESSION, verdict="pass", reviewer="thinker", concerns=None, note="",
           target=proposal, plan_digest=_file_sha256(proposal), scope=None), store=ostore)
    assert reviewed.ok, reviewed.detail
    d = cli.cmd_replan(ns(session=SESSION, plan=proposal), store=ostore)

    assert d.ok, (d.detail, d.data.get("blockers"))
    state = ostore.load(SESSION)
    assert state.plan_path == proposal
    assert state.stage(1).outcome.status == StageStatus.PASSED.value
    assert state.stage(1).outcome.actual == "done before the order chose the form"
    assert state.node == "PLAN_READY" and state.approval.armed and not state.approval.passed, \
        "the form migration re-arms the plan approval"
    from agentctl import effort
    replans = [e for e in state.history if e.get("event") == "replan"]
    assert replans and replans[-1]["change_class"] == effort.OPERATIVE_CLASS, \
        "the migration replan is counted operative"


def test_approve_refuses_a_plan_rewritten_in_the_old_form(ostore, home, armed_env, tmp_path):
    """A plan whose file holds the old form when approval re-reads it (a plan registered before
    the change) is refused by approve itself; it does not attest to an old-form stage."""
    plan = _plan_ready(ostore, home, tmp_path)
    Path(plan).write_text(Path(_plan(tmp_path, describe=False, name="scratch.toml")).read_text(
        encoding="utf-8"), encoding="utf-8")

    d = cli.cmd_approve(ns(session=SESSION, by="user"), store=ostore)

    assert d.ok is False
    problems = " | ".join(d.data.get("problems", []) + d.data.get("blockers", []))
    for part in _OLD_FORM_REFUSAL:
        assert part in problems, problems
    assert ostore.load(SESSION).node != "APPROVED"


def test_the_converted_form_of_a_plan_keeps_the_stage_form_and_a_replan_of_it_is_refused(
        ostore, home, armed_env, tmp_path):
    """`plan-convert` moves the bytes of a plan into a tree and never rewords them, so an
    old-form stage stays old-form in its output; the way on the converter's own message names,
    `replan --plan <converted index>`, meets the refusal and describes the stage."""
    from agentctl import plan as plan_module, plan_convert

    _plan_ready(ostore, home, tmp_path)
    source = _plan(tmp_path, describe=False, name="old-form.toml")
    out = tmp_path / "converted"

    converted = plan_convert.cmd_plan_convert(ns(plan=source, out=str(out), format="json"))

    assert converted.ok, converted.detail
    index = converted.data["index"]
    stage = plan_module.load_plan(index).stages[0]
    assert stage.means.means and stage.means.method and stage.place is None

    d = cli.cmd_replan(ns(session=SESSION, plan=index), store=ostore)

    assert d.detail.startswith("replan blocked"), d.detail
    _stage_form_refusal(d)


def test_present_essence_refuses_a_diverged_plan(ostore, home, armed_env, tmp_path):
    plan = _plan_ready(ostore, home, tmp_path)
    Path(plan).write_text(_plan_text(tmp_path, DIVERGED), encoding="utf-8")
    rendering = tmp_path / "essence.txt"
    rendering.write_text("The plan, in essence.\n", encoding="utf-8")

    d = cli.cmd_present_plan(ns(session=SESSION, kind="essence", rendering_file=str(rendering),
                                emit_skeleton=False, plan=None), store=ostore)

    assert d.ok is False and "diverges from the agreed" in _blockers(d)
    assert ostore.load(SESSION).plan_presentations[-1:] and all(
        p.kind != "essence" for p in ostore.load(SESSION).plan_presentations)


# --- the essence of a root session that skipped the gate says so --------------------------

_ROOT_EXEMPTIONS = [
    (ORDER_EXEMPT_HOST, _exempt_host),
    (ORDER_EXEMPT_HOOK, _exempt_hook),
    (ORDER_EXEMPT_CHANNEL, _exempt_channel),
]


def _exempt_root_with_plan(store, monkeypatch, tmp_path, plant):
    plant(monkeypatch, tmp_path)
    _start(store)
    assert _classify(store).ok
    assert cli.cmd_plan(ns(session=SESSION), store=store).ok
    d = cli.cmd_submit_plan(ns(session=SESSION, plan=_plan(tmp_path)), store=store)
    assert d.ok, (d.detail, d.data)


def _essence(store, tmp_path: Path, text: str):
    from agentctl import grounding_gate
    from agentctl.plan import load_plan
    from agentctl.render import render_plan_grants
    doc = load_plan(store.load(SESSION).plan_path)
    grants = render_plan_grants(doc, fmt="compact")
    rendering = tmp_path / "essence.txt"
    rendering.write_text(
        "\n".join([text, grants, cli._generalizations_block(doc), grounding_gate.overrides_block(doc)]),
        encoding="utf-8")
    return cli.cmd_present_plan(ns(session=SESSION, kind="essence", rendering_file=str(rendering),
                                   emit_skeleton=False, plan=None), store=store)


def _essence_receipts(store) -> list:
    return [p for p in store.load(SESSION).plan_presentations if p.kind == "essence"]


@pytest.mark.parametrize("reason, plant", _ROOT_EXEMPTIONS)
def test_essence_of_an_exempt_root_refuses_without_the_exemption_line(
        ostore, home, armed_env, monkeypatch, tmp_path, reason, plant):
    _exempt_root_with_plan(ostore, monkeypatch, tmp_path, plant)

    d = _essence(ostore, tmp_path, "The plan, in essence.\n")

    assert d.ok is False and d.action == "noop"
    assert f"[order-exempt: {reason}]" in d.detail
    assert d.data["exemption_line"] == f"[order-exempt: {reason}]"
    assert _essence_receipts(ostore) == []


@pytest.mark.parametrize("reason, plant", _ROOT_EXEMPTIONS)
def test_essence_of_an_exempt_root_with_the_line_is_stamped(
        ostore, home, armed_env, monkeypatch, tmp_path, reason, plant):
    _exempt_root_with_plan(ostore, monkeypatch, tmp_path, plant)

    d = _essence(ostore, tmp_path, f"[order-exempt: {reason}]\nThe plan, in essence.\n")

    assert d.ok, d.detail
    assert len(_essence_receipts(ostore)) == 1


def test_essence_of_an_exempt_root_refuses_the_line_of_another_reason(
        ostore, home, armed_env, monkeypatch, tmp_path):
    _exempt_root_with_plan(ostore, monkeypatch, tmp_path, _exempt_host)

    d = _essence(ostore, tmp_path, f"[order-exempt: {ORDER_EXEMPT_HOOK}]\nThe plan.\n")

    assert d.ok is False and f"[order-exempt: {ORDER_EXEMPT_HOST}]" in d.detail
    assert _essence_receipts(ostore) == []


def test_essence_of_an_armed_root_needs_no_exemption_line(ostore, home, armed_env, tmp_path):
    _plan_ready(ostore, home, tmp_path)

    d = _essence(ostore, tmp_path, "The plan, in essence.\n")

    assert d.ok, d.detail
    assert len(_essence_receipts(ostore)) == 1


def test_essence_of_a_root_with_no_recorded_exemption_needs_no_line(
        ostore, home, armed_env, monkeypatch, tmp_path):
    _exempt_root_with_plan(ostore, monkeypatch, tmp_path, _exempt_host)
    state = ostore.load(SESSION)
    state.order_agreement_exemption = ""
    ostore.save(state)

    d = _essence(ostore, tmp_path, "The plan, in essence.\n")

    assert d.ok, d.detail


def test_essence_of_a_linked_child_needs_no_exemption_line(
        ostore, home, armed_env, monkeypatch, tmp_path):
    _exempt_root_with_plan(ostore, monkeypatch, tmp_path, _exempt_host)
    state = ostore.load(SESSION)
    state.parent_link = {"parent_session": "p", "stage_index": 1, "depth": 1, "norm_digest": "x"}
    ostore.save(state)

    d = _essence(ostore, tmp_path, "The plan, in essence.\n")

    assert d.ok, d.detail


def test_essence_of_a_spawned_child_needs_no_exemption_line(
        ostore, home, armed_env, monkeypatch, tmp_path):
    _exempt_root_with_plan(ostore, monkeypatch, tmp_path, _exempt_host)
    monkeypatch.setenv("AGENT_RECURSION_DEPTH", "1")

    d = _essence(ostore, tmp_path, "The plan, in essence.\n")

    assert d.ok, d.detail


def test_essence_of_a_child_classified_as_one_needs_no_exemption_line(
        ostore, home, armed_env, monkeypatch, tmp_path):
    _exempt_root_with_plan(ostore, monkeypatch, tmp_path, _exempt_spawned)
    assert ostore.load(SESSION).order_agreement_exemption == ORDER_EXEMPT_SPAWNED

    d = _essence(ostore, tmp_path, "The plan, in essence.\n")

    assert d.ok, d.detail


def test_present_replan_diff_refuses_a_diverging_proposal(ostore, home, armed_env, tmp_path):
    _plan_ready(ostore, home, tmp_path)
    proposal = _plan(tmp_path, replace=DIVERGED, name="proposal.toml")
    rendering = tmp_path / "diff.txt"
    rendering.write_text("The proposed change.\n", encoding="utf-8")

    d = cli.cmd_present_plan(ns(session=SESSION, kind="replan_diff", rendering_file=str(rendering),
                                emit_skeleton=False, plan=proposal), store=ostore)

    assert d.ok is False and "diverges from the agreed" in _blockers(d)


# --- challenges -----------------------------------------------------------------------


def _plan_review(store, verdict="revise", concerns=None, *, reviewer="thinker", scope=None,
                 plan_digest=None):
    return cli.cmd_plan_review(
        ns(session=SESSION, verdict=verdict, reviewer=reviewer, concerns=concerns, note="",
           target=None, plan_digest=plan_digest, scope=scope), store=store)


def _file_sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _challenge(store, tmp_path: Path, state=None, text="the second requirement is not what I ordered") -> str:
    """Make sure a plan is under review and record one blocking understanding concern;
    return the id of the challenge it opened."""
    state = store.load(SESSION)
    if not state.plan_path:
        assert cli.cmd_plan(ns(session=SESSION), store=store).ok
        d = cli.cmd_submit_plan(ns(session=SESSION, plan=_plan(tmp_path)), store=store)
        assert d.ok, (d.detail, d.data)
    d = _plan_review(store, concerns=[f"blocking: understanding: {text}"])
    assert d.ok, (d.detail, d.data.get("blockers"))
    challenges = [c for c in store.load(SESSION).order_challenges if c.status == CHALLENGE_OPEN]
    assert len(challenges) == 1, challenges
    return challenges[0].id


def test_blocking_understanding_concern_is_recorded_as_a_challenge(
        ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)

    challenge_id = _challenge(ostore, tmp_path)

    state = ostore.load(SESSION)
    [challenge] = state.order_challenges
    assert challenge.id == challenge_id and challenge.status == CHALLENGE_OPEN
    assert challenge.reviewer == "thinker" and "second requirement" in challenge.text
    assert challenge.understanding_sha256 == state.order_agreement.understanding_sha256
    assert challenge_id in state.plan_review.stable_ids


@pytest.fixture
def review_gate(monkeypatch):
    """The plan-review gate on, so a `revise` verdict holds the plan the way it does live."""
    monkeypatch.setenv("AGENTCTL_PLAN_REVIEW", "1")


def _held_by_review(store, plan: str) -> list[str]:
    return gates.plan_review_blockers(store.load(SESSION), plan)


def test_a_challenged_understanding_concern_does_not_hold_the_plan_review(
        ostore, home, armed_env, review_gate, tmp_path):
    plan = _plan_ready(ostore, home, tmp_path)

    _challenge(ostore, tmp_path)

    assert _held_by_review(ostore, plan) == []


def test_an_ordinary_blocking_concern_holds_the_plan_review(
        ostore, home, armed_env, review_gate, tmp_path):
    plan = _plan_ready(ostore, home, tmp_path)

    d = _plan_review(ostore, concerns=["blocking: stage:1 the verify command proves nothing"])

    assert d.ok is False and "does not clear the gate" in d.detail
    assert any("revise" in b for b in _held_by_review(ostore, plan))


def test_an_open_challenge_blocks_the_gate_until_dismissed(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    challenge_id = _challenge(ostore, tmp_path)
    state = ostore.load(SESSION)

    blockers = gates.order_agreement_blockers(state, None)
    assert any(challenge_id in b for b in blockers), blockers
    d = cli.cmd_approve(ns(session=SESSION, by="user"), store=ostore)
    assert d.ok is False and challenge_id in _blockers(d)

    _user_answers(order_dismiss_marker(challenge_id))
    dismissed = cli.cmd_order_challenge_dismiss(
        ns(session=SESSION, id=challenge_id, note="the user confirms R2 as written"), store=ostore)
    assert dismissed.ok, dismissed.detail
    state = ostore.load(SESSION)
    assert state.order_challenges[0].status == CHALLENGE_DISMISSED
    assert gates.order_agreement_blockers(state, None) == []


def test_dismiss_needs_a_note(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    challenge_id = _challenge(ostore, tmp_path)
    _user_answers(order_dismiss_marker(challenge_id))

    d = cli.cmd_order_challenge_dismiss(ns(session=SESSION, id=challenge_id, note="  "), store=ostore)

    assert d.ok is False and "--note" in d.detail
    assert ostore.load(SESSION).order_challenges[0].status == CHALLENGE_OPEN


def test_dismiss_needs_the_users_answer_to_its_own_marker(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    challenge_id = _challenge(ostore, tmp_path)
    _user_answers(order_dismiss_marker("some-other-id"))
    _user_answers(order_dismiss_marker(challenge_id), choose_marked=False)

    d = cli.cmd_order_challenge_dismiss(ns(session=SESSION, id=challenge_id, note="fine"), store=ostore)

    assert d.ok is False and "needs the user's own answer" in d.detail
    assert ostore.load(SESSION).order_challenges[0].status == CHALLENGE_OPEN


def test_dismiss_refuses_an_answer_given_before_the_challenge(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    challenge_id = _challenge(ostore, tmp_path)
    challenge = ostore.load(SESSION).order_challenges[0]
    _user_answers(order_dismiss_marker(challenge_id), at=challenge.at - 60)

    d = cli.cmd_order_challenge_dismiss(ns(session=SESSION, id=challenge_id, note="fine"), store=ostore)

    assert d.ok is False
    assert ostore.load(SESSION).order_challenges[0].status == CHALLENGE_OPEN


def test_notes_and_advisory_understanding_concerns_open_nothing(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok
    assert cli.cmd_submit_plan(ns(session=SESSION, plan=_plan(tmp_path)), store=ostore).ok

    assert _plan_review(ostore, "pass", ["note: understanding: R2 reads thin to me"]).ok

    assert ostore.load(SESSION).order_challenges == []


def test_an_ordinary_concern_opens_no_challenge(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok
    assert cli.cmd_submit_plan(ns(session=SESSION, plan=_plan(tmp_path)), store=ostore).ok

    _plan_review(ostore, concerns=["blocking: stage:1 the verify command proves nothing"])

    assert ostore.load(SESSION).order_challenges == []


@pytest.mark.parametrize("plant", [_exempt_host, _exempt_hook, _exempt_spawned, _exempt_channel])
def test_an_exempt_session_opens_no_challenge_and_keeps_the_concern_ordinary(
        ostore, armed_env, review_gate, monkeypatch, tmp_path, plant):
    plant(monkeypatch, tmp_path)
    _start(ostore)
    assert _classify(ostore).ok and ostore.load(SESSION).order_agreement_armed is False
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok
    plan = _plan(tmp_path)
    assert cli.cmd_submit_plan(ns(session=SESSION, plan=plan), store=ostore).ok

    d = _plan_review(ostore, concerns=["blocking: understanding: the second requirement is not what I ordered"])

    assert ostore.load(SESSION).order_challenges == []
    assert d.ok is False and any("revise" in b for b in _held_by_review(ostore, plan))


def test_a_linked_child_opens_no_challenge_and_keeps_the_concern_ordinary(
        ostore, armed_env, review_gate, tmp_path):
    _start(ostore)
    state = ostore.load(SESSION)
    state.parent_link = {"parent_session": "p", "stage_index": 1, "depth": 1, "norm_digest": "x"}
    ostore.save(state)
    assert _classify(ostore).ok
    assert ostore.load(SESSION).order_agreement_exemption == ORDER_EXEMPT_LINKED
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok
    plan = _plan(tmp_path)
    assert cli.cmd_submit_plan(ns(session=SESSION, plan=plan), store=ostore).ok

    d = _plan_review(ostore, concerns=["blocking: understanding: the second requirement is not what I ordered"])

    assert ostore.load(SESSION).order_challenges == []
    assert d.ok is False and any("revise" in b for b in _held_by_review(ostore, plan))


def test_classify_stays_armed_on_a_claude_host_despite_an_explicit_cursor_host_flag(
        ostore, armed_env, monkeypatch):
    monkeypatch.setattr(runtime_host, "detect_host", lambda: None)
    _start(ostore)
    monkeypatch.setattr(runtime_host, "detect_host", lambda: runtime_host.HOST_CLAUDE)

    assert _classify(ostore, host="cursor").ok

    state = ostore.load(SESSION)
    assert state.runtime_host == "cursor"
    assert state.order_agreement_armed is True and state.order_agreement_exemption == ""


def test_a_reraise_of_an_open_challenge_opens_nothing(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    challenge_id = _challenge(ostore, tmp_path)

    d = _plan_review(ostore, concerns=[f"blocking: re:{challenge_id} understanding: still not what I ordered"])

    assert d.ok, d.detail
    state = ostore.load(SESSION)
    assert [c.id for c in state.order_challenges] == [challenge_id]
    assert not any("plan blocked" in b for b in gates.plan_review_blockers(state, state.plan_path))


def test_a_reraise_of_a_dismissed_challenge_opens_nothing_while_the_understanding_stands(
        ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    challenge_id = _challenge(ostore, tmp_path)
    _user_answers(order_dismiss_marker(challenge_id))
    assert cli.cmd_order_challenge_dismiss(
        ns(session=SESSION, id=challenge_id, note="settled"), store=ostore).ok

    _plan_review(ostore, concerns=[f"blocking: re:{challenge_id} understanding: asking again"])

    state = ostore.load(SESSION)
    assert [c.id for c in state.order_challenges] == [challenge_id]
    assert gates.order_agreement_blockers(state, None) == []


def test_a_reraise_after_a_new_agreement_opens_a_fresh_challenge(ostore, home, armed_env, tmp_path):
    path = _agreed(ostore, home, tmp_path)
    challenge_id = _challenge(ostore, tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace("hand-work", "toil"), encoding="utf-8")
    assert _submit(ostore, path).ok and _review(ostore).ok and _present(ostore, tmp_path).ok
    _confirm_delivery(ostore)
    _user_answers(_marker_of(path), at=time.time() + 5)
    assert _agree(ostore).ok
    assert ostore.load(SESSION).order_challenges[0].status == CHALLENGE_REAGREED

    _plan_review(ostore, concerns=[f"blocking: re:{challenge_id} understanding: it still is not right"])

    statuses = {c.id: c.status for c in ostore.load(SESSION).order_challenges}
    assert statuses.pop(challenge_id) == CHALLENGE_REAGREED
    assert list(statuses.values()) == [CHALLENGE_OPEN]


UNDERSTANDING_CONCERN = "blocking: understanding: the second requirement is not what I ordered"


def _understanding_entries(state):
    return [e for e in state.concern_ledger.values() if "second requirement" in e.text]


def test_a_stage_scoped_understanding_concern_opens_no_challenge(ostore, home, armed_env, tmp_path):
    _plan_ready(ostore, home, tmp_path)

    d = _plan_review(ostore, scope="stage:1", concerns=[UNDERSTANDING_CONCERN])

    state = ostore.load(SESSION)
    assert d.ok, d.detail
    [entry] = _understanding_entries(state)
    assert entry.status != CONCERN_OPEN
    assert state.order_challenges == []
    assert gates.order_agreement_blockers(state, None) == []


def test_a_post_pass_understanding_concern_opens_a_challenge_that_blocks_the_gate(
        ostore, home, armed_env, tmp_path):
    plan = _plan_ready(ostore, home, tmp_path)
    assert _plan_review(ostore, "pass", plan_digest=_file_sha256(plan)).ok

    d = _plan_review(ostore, concerns=[UNDERSTANDING_CONCERN])

    state = ostore.load(SESSION)
    assert d.data.get("plan_review_post_pass_unevidenced") is True
    [entry] = _understanding_entries(state)
    assert entry.status != CONCERN_OPEN
    [challenge] = state.order_challenges
    assert challenge.status == CHALLENGE_OPEN and "second requirement" in challenge.text
    assert any(challenge.id in b for b in gates.order_agreement_blockers(state, None))
    approve = cli.cmd_approve(ns(session=SESSION, by="user"), store=ostore)
    assert approve.ok is False and challenge.id in _blockers(approve)


@pytest.mark.parametrize("marker", ["C1: ", "c2: ", "C3: "])
def test_a_marked_understanding_concern_opens_a_challenge(
        ostore, home, armed_env, tmp_path, marker):
    _plan_ready(ostore, home, tmp_path)

    _plan_review(ostore, concerns=[f"blocking: {marker}understanding: the second requirement is wrong"])

    [challenge] = ostore.load(SESSION).order_challenges
    assert challenge.status == CHALLENGE_OPEN and "second requirement" in challenge.text


def test_a_marked_concern_about_another_part_opens_no_challenge(ostore, home, armed_env, tmp_path):
    _plan_ready(ostore, home, tmp_path)

    _plan_review(ostore, concerns=["blocking: C2: stage:1 the verify command proves nothing"])

    assert ostore.load(SESSION).order_challenges == []


def test_a_marked_note_about_the_understanding_opens_no_challenge(ostore, home, armed_env, tmp_path):
    _plan_ready(ostore, home, tmp_path)

    _plan_review(ostore, concerns=["note: C2: understanding: R2 reads thin to me"])

    assert ostore.load(SESSION).order_challenges == []


def test_a_challenged_understanding_concern_does_not_hold_a_topo_unit_review(
        ostore, home, armed_env, tmp_path):
    from agentctl.plan import load_plan, review_ids
    plan = _plan_ready(ostore, home, tmp_path)
    unit = next(r for r in review_ids(load_plan(plan)) if r.startswith("unit:"))

    d = _plan_review(ostore, concerns=[UNDERSTANDING_CONCERN], scope=f"topo:{unit}")

    state = ostore.load(SESSION)
    assert d.ok, d.detail
    assert state.plan_pair_reviews[unit].verdict == "revise"
    assert len(state.order_challenges) == 1
    assert gates.pair_status(state, load_plan(plan), plan, unit) == "current"
    assert any(state.order_challenges[0].id in b for b in gates.order_agreement_blockers(state, None))


def test_a_topo_unit_review_with_an_ordinary_concern_beside_the_challenged_one_still_revises(
        ostore, home, armed_env, tmp_path):
    from agentctl.plan import load_plan, review_ids
    plan = _plan_ready(ostore, home, tmp_path)
    unit = next(r for r in review_ids(load_plan(plan)) if r.startswith("unit:"))

    _plan_review(ostore, concerns=[UNDERSTANDING_CONCERN, "blocking: the unit proves nothing"],
                 scope=f"topo:{unit}")

    state = ostore.load(SESSION)
    assert gates.pair_status(state, load_plan(plan), plan, unit) == "revise"


def test_an_order_coverage_concern_still_blocks_as_an_ordinary_revise(
        ostore, home, armed_env, review_gate, tmp_path):
    plan = _plan_ready(ostore, home, tmp_path)

    d = _plan_review(ostore, concerns=["blocking: order: R2 has no stage that covers it"])

    assert d.ok is False and "does not clear the gate" in d.detail
    assert ostore.load(SESSION).order_challenges == []
    assert any("revise" in b for b in _held_by_review(ostore, plan))


def _unarmed_host(mp, store):
    mp.setattr(runtime_host, "detect_host", lambda: None)


def _linked_child(mp, store):
    state = store.load(SESSION)
    state.parent_link = {"parent_session": "p", "stage_index": 1, "depth": 1, "norm_digest": "x"}
    store.save(state)


@pytest.mark.parametrize("plant", [_unarmed_host, _linked_child], ids=["unarmed", "linked-child"])
def test_an_understanding_concern_blocks_the_plan_review_where_the_gate_is_not_armed(
        ostore, home, armed_env, review_gate, monkeypatch, tmp_path, plant):
    _start(ostore)
    plant(monkeypatch, ostore)
    assert _classify(ostore).ok
    assert ostore.load(SESSION).order_agreement_armed is False
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok
    plan = _plan(tmp_path)
    d = cli.cmd_submit_plan(ns(session=SESSION, plan=plan), store=ostore)
    assert d.ok, (d.detail, d.data)

    d = _plan_review(ostore, concerns=[UNDERSTANDING_CONCERN])

    assert d.ok is False and "does not clear the gate" in d.detail
    assert ostore.load(SESSION).order_challenges == []
    assert any("revise" in b for b in _held_by_review(ostore, plan))


# --- sub-plans, arming at the root, the staged draft, the status line ----------------


def _push_child(store, tmp_path: Path):
    state = store.load(SESSION)
    state.node = "EXECUTING"
    state.route = "IN_THREAD"
    state.approval = GateRecord("plan_approval", armed=True, passed=True, by="user")
    store.save(state)
    return cli.cmd_push_subplan(
        ns(session=SESSION, plan=str(tmp_path / "child.toml"), task=None, originating_stage=1),
        store=store)


def test_a_pushed_sub_plan_leaves_the_gate_and_the_pop_restores_the_agreement(
        ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    agreed = ostore.load(SESSION).order_agreement
    challenge_id = _challenge(ostore, tmp_path)

    pushed = _push_child(ostore, tmp_path)

    child = ostore.load(SESSION)
    assert pushed.ok, pushed.detail
    assert child.order_agreement is None and child.order_challenges == []
    assert gates.order_agreement_active(child) is False
    assert gates.order_agreement_blockers(child, None) == []
    assert cli.cmd_status(ns(session=SESSION), store=ostore).data["order_agreement"] is None

    child.node = "RESOLVED"
    child.resolution = GateRecord("resolution", armed=True, passed=True, by="user")
    ostore.save(child)
    popped = cli.cmd_pop_subplan(ns(session=SESSION), store=ostore)

    restored = ostore.load(SESSION)
    assert popped.ok, popped.detail
    assert restored.order_agreement == agreed
    assert [c.id for c in restored.order_challenges] == [challenge_id]
    assert gates.order_agreement_active(restored) is True


def test_a_root_session_with_a_parent_norm_and_no_parent_link_is_armed_and_held(
        ostore, home, armed_env, tmp_path):
    _start(ostore)
    assert _classify(ostore).ok
    state = ostore.load(SESSION)
    assert state.parent_link is None and state.order_agreement_armed is True
    assert cli.cmd_plan(ns(session=SESSION), store=ostore).ok
    plan = _plan(tmp_path, replace={"parent_norm": 'parent_norm = "the stage that ordered this"'})
    assert 'parent_norm = "the stage' in Path(plan).read_text(encoding="utf-8")

    d = cli.cmd_submit_plan(ns(session=SESSION, plan=plan), store=ostore)

    assert d.ok is False and "no agreed order understanding" in _blockers(d)


def test_order_submit_refuses_a_staged_draft_before_the_agreement(ostore, home, armed_env, tmp_path):
    _presented(ostore, tmp_path)

    d = _submit(ostore, Path(_plan(tmp_path)))

    assert d.ok is False and "has not agreed this session's order" in d.detail
    assert ostore.load(SESSION).order_draft_path != _plan(tmp_path)


def test_order_submit_accepts_a_staged_draft_after_the_agreement(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    staged = Path(_plan(tmp_path))

    d = _submit(ostore, staged)

    assert d.ok, d.detail
    assert ostore.load(SESSION).order_draft_path == str(staged)


def test_the_agreement_status_is_null_where_the_gate_is_inactive(ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)
    assert cli.cmd_status(ns(session=SESSION), store=ostore).data["order_agreement"] is not None
    state = ostore.load(SESSION)
    state.order_agreement_armed = False
    ostore.save(state)

    status = cli.cmd_status(ns(session=SESSION), store=ostore)

    assert status.data["order_agreement"] is None
    assert ostore.load(SESSION).order_agreement is not None


def test_the_transcript_is_not_evidence_of_the_users_answer(
        ostore, home, armed_env, monkeypatch, tmp_path):
    from lib import ask_evidence

    def read_a_transcript(*_a, **_k):
        raise AssertionError("order-agree read a transcript")

    _presented(ostore, tmp_path)
    from agentctl import cli_common, cli_final, cli_plan, cli_results
    for module in (cli, cli_common, cli_final, cli_plan, cli_results):
        monkeypatch.setattr(module, "_present_plan_transcript", read_a_transcript)
    monkeypatch.setattr(ask_evidence, "ask_after_event", read_a_transcript)

    d = _agree(ostore)

    assert d.ok is False and "needs the user's own answer" in d.detail
    assert ostore.load(SESSION).order_agreement is None


def test_the_agreement_records_the_anchor_time_and_the_rendering_digest(
        ostore, home, armed_env, tmp_path):
    _agreed(ostore, home, tmp_path)

    agreement = ostore.load(SESSION).order_agreement
    stamp = delivery.read_stamp(_state_file(home))

    assert agreement.anchor_at == stamp.verified_ts
    assert agreement.rendering_sha256 == stamp.rendering_sha256 and agreement.rendering_sha256


def test_a_foreign_stamp_refusal_says_a_fresh_ask_is_needed(ostore, home, armed_env, tmp_path):
    path = _presented(ostore, tmp_path)
    assert _present(ostore, tmp_path, text=RENDERING + "\nAnd one more sentence.\n").ok
    _user_answers(_marker_of(path))

    d = _agree(ostore)

    assert "another rendering" in d.detail and "fresh ask" in d.detail


# --- structure ---------------------------------------------------------------------


def test_the_new_verbs_are_user_authority_verbs():
    from lib import widening_targets

    assert {"order-agree", "order-challenge-dismiss"} <= set(widening_targets.AGENTCTL_USER_AUTHORITY_VERBS)


# `plan_path` is where an act changes what the session executes. Every function in the engine
# that assigns it either runs the agreement gate first, or states below why it need not.
_PLAN_PATH_REASONS = {
    "cli_control.py:cmd_push_subplan": "a sub-plan frame keeps the parent's agreement fields and does not carry the top-level order",
    "cli_control.py:cmd_pop_subplan": "restores the frame it pushed, agreement fields included",
    "cli_session.py:cmd_reset": "a reset clears the session, agreement included",
    "cli_replan.py:_renormalize_replan": "reached only from _replan_closure_gates, after its agreement refusal",
    "cli_replan.py:_replan_norm_and_premise_gates": "a _cmd_replan phase that runs after _replan_closure_gates' agreement refusal",
    "cli_replan.py:_replan_apply_no_change": "a _cmd_replan phase that runs after _replan_closure_gates' agreement refusal",
    "cli_replan.py:_replan_apply_refinement": "a _cmd_replan phase that runs after _replan_closure_gates' agreement refusal",
    "cli_replan.py:_replan_apply_substantive": "a _cmd_replan phase that runs after _replan_closure_gates' agreement refusal",
    "carry_forward.py:_restamp": "rebinds a review record's own plan_path, not the session's",
    "carry_forward.py:_rebind": "rebinds a pair or unit record's own plan_path, not the session's",
}


def _plan_path_assigners() -> dict[str, list[ast.AST]]:
    found: dict[str, list[ast.AST]] = {}
    for source in (SCRIPTS / "agentctl").glob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(func):
                targets = []
                if isinstance(node, ast.Assign):
                    targets = node.targets
                elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                    targets = [node.target]
                if any(isinstance(t, ast.Attribute) and t.attr == "plan_path" for t in targets):
                    found.setdefault(f"{source.name}:{func.name}", []).append(func)
                    break
    return found


def _calls_agreement_gate(func: ast.AST) -> bool:
    for node in ast.walk(func):
        if isinstance(node, ast.Name) and node.id == "_order_agreement_refusal":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "order_agreement_blockers":
            return True
    return False


def test_every_plan_path_assignment_is_behind_the_gate_or_has_a_stated_reason():
    ungated = []
    for where, [func, *_] in _plan_path_assigners().items():
        if where in _PLAN_PATH_REASONS or _calls_agreement_gate(func):
            continue
        ungated.append(where)
    assert ungated == [], (
        "these functions assign plan_path without calling the order-agreement gate: "
        f"{ungated}; gate them or add a reason to _PLAN_PATH_REASONS")


def test_the_assignment_scan_sees_the_gated_acts():
    gated = {w.split(":", 1)[1] for w, [f, *_] in _plan_path_assigners().items() if _calls_agreement_gate(f)}
    assert {"cmd_submit_plan"} <= gated


def test_non_test_sources_never_read_the_mutant_variable():
    offenders = []
    for root in (SCRIPTS, REPO_ROOT / "skills", REPO_ROOT / "hooks"):
        if not root.exists():
            continue
        for source in root.rglob("*"):
            if source.suffix not in {".py", ".sh"} or "tests" in source.parts:
                continue
            if ENV in source.read_text(encoding="utf-8", errors="replace"):
                offenders.append(str(source.relative_to(REPO_ROOT)))
    assert offenders == []


# --- the negative control: each planted defect is caught ---------------------------------

def _kill(mutant: str) -> None:
    assert mutant in MUTANTS, f"{mutant} is not in the mutant table"
    env = {**os.environ, ENV: mutant}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", f"{Path(__file__)}::{_KILLERS[mutant]}", "-q",
         "-p", "no:cacheprovider", "--tb=no", "-rf"],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=900,
    )

    assert result.returncode == 1, (mutant, result.returncode, result.stdout[-800:])
    assert f"::{_KILLERS[mutant]}" in result.stdout, (mutant, result.stdout[-800:])


def test_the_killer_table_names_every_agreement_mutant():
    assert set(_KILLERS) <= set(MUTANTS)


@pytest.mark.core_trace_first
@pytest.mark.skipif(bool(os.environ.get(ENV)), reason="the file is already running under a mutant")
@pytest.mark.parametrize("mutant", sorted(_KILLERS))
def test_agreement_mutant_is_killed(mutant):
    _kill(mutant)
