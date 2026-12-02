"""The order part of a spawn's brief and the size line that requires it (delegation by size,
parts one and two).

`spawn-specialist.py` draws the size line through `classify.above_threshold` /
`plan.stage_above_threshold` (`agentctl.brief_order.resolve_size`) and refuses a brief above it
unless the brief carries the five order parts: place, what is missing, product, acceptance
checks, binding conditions. Three size sources: the executed stage's own declaration
(`--stage-index` of a stage whose executor is `spawn:<kind>`), the class of the session a spawn
names with `--session` and a size declaration when that session has an agreed order (handed
planning: planning's own order with the whole agreed order as material), and the explicit
`--declared-size` / `--size-flags`.

Every test drives `spawn-specialist.py` through `main` / `assembled_prompt`; plans are
hand-written TOML in `tmp_path`, so nothing depends on the directory the tests run from and no
model, session or config of the machine is read (the thresholds are patched in, the state root
and the environment are the test's own).
"""
from __future__ import annotations

import io
import json
import re
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_subplan_presentation_dispatch as base
from agentctl import (brief_order, classify, cli_approval, cli_common, cli_order, cli_plan, cli_replan,
                      gates, own_contour, submission, sub_plan)
from agentctl import plan as plan_mod
from agentctl.config import Thresholds
from agentctl.state import OrderAgreement, SessionState
from agentctl.store import FileStateStore
from order_agreement_mutants import MUTANTS, mutant, script_module  # noqa: F401  (autouse fixture)
from test_order_agreement import SESSION, home, ostore  # noqa: F401  (fixtures)
from test_order_phase import _LINES, SIDES, _draft
from test_order_two_sides import _agree_two_sided, _revise
from test_subplan_presentation_dispatch import (  # noqa: F401  (fixtures)
    CHILD, PARENT, _env, contour, home_store,
)

MOD = script_module("spawn-specialist.py")
PLAN_REVIEW = script_module("plan-review-topological.py")

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "brief_order_part"

TIGHT = Thresholds({
    "small-change-max-lines": "50",
    "substantive-wall-clock-min": "10",
    "effort-stage-minutes-small": "5",
    "effort-stage-minutes-medium": "8",
    "effort-stage-minutes-large": "20",
})
LOOSE = Thresholds({
    "small-change-max-lines": "500",
    "substantive-wall-clock-min": "10",
    "effort-stage-minutes-small": "5",
    "effort-stage-minutes-medium": "8",
    "effort-stage-minutes-large": "20",
})

PART_NAMES = ("place", "what is missing", "product", "acceptance checks", "binding conditions")
FULL_BRIEF = (
    "Place: the spawner, relied on by every specialist.\n"
    "What is missing: a brief above the line states no order.\n"
    "Product: the five-part check.\n"
    "Acceptance checks: a brief lacking a part is refused.\n"
    "Binding conditions: none\n"
)
FULL_BRIEF_LINES = FULL_BRIEF.splitlines()
KINDS = ("developer", "tech-writer", "thinker", "planner", "code-reviewer")

META = """[meta]
weight_class = "small_change"
task_id = "brief-order-part"
goal = "check the brief"
done_criterion = "the brief is checked"
criterion_type = "measurable"
"""


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """A spawn that reads nothing of the machine: no own engine session, the thresholds the
    test names, the cost log in tmp_path, the state root an empty directory."""
    monkeypatch.delenv(MOD.OWN_SESSION_ENV, raising=False)
    monkeypatch.setattr(MOD, "COST_LOG", tmp_path / "spawn-costs.jsonl")
    monkeypatch.setattr(MOD, "Thresholds", lambda: TIGHT)
    (tmp_path / "state").mkdir()


def _stage(index: int = 1, *, executor: str = "spawn:developer", place: "str | None" = "the engine",
           size: str = "declared_size = 400", conditions: "str | None" = "binding_conditions = []") -> str:
    lines = [
        "[[stage]]", f"index = {index}", f'title = "stage {index}"', f'executor = "{executor}"',
        'expected_result_image = "the product"', 'criterion_type = "measurable"',
        'done_criterion = "the check passes"', "depends_on = []",
    ]
    if place is not None:
        lines.append(f'place = "{place}"')
    if size:
        lines.append(size)
    if conditions:
        lines.append(conditions)
    return "\n".join(lines) + "\n"


def _plan(tmp_path: Path, *stages: str, meta_extra: str = "") -> Path:
    path = tmp_path / "plan.toml"
    path.write_text(META + meta_extra + "\n" + "\n".join(stages or (_stage(),)), encoding="utf-8")
    return path


def _plain_brief(tmp_path: Path) -> Path:
    path = tmp_path / "brief.md"
    path.write_text("A plain brief, not a plan.\n", encoding="utf-8")
    return path


def _argv(plan: Path, *, kind: str = "developer", stage: "int | None" = None, constraints: str = "",
          extra: "list[str] | None" = None) -> list[str]:
    argv = ["--kind", kind, "--plan", str(plan), "--done-criterion", "tests green",
            "--criterion-type", "measurable", "--complexity", "medium", "--effort", "high",
            "--state-root", str(plan.parent / "state")]
    if stage is not None:
        argv += ["--stage-index", str(stage)]
    if constraints:
        argv += ["--constraints", constraints]
    return argv + (extra or [])


def _run(argv: list[str]) -> "tuple[int, str, str]":
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = MOD.main(argv + ["--dry-run"])
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
    return rc, out.getvalue(), err.getvalue()


def _prompt(argv: list[str]) -> str:
    return MOD.assembled_prompt(argv)


def _todays_prompt(argv: list[str], monkeypatch) -> str:
    """The prompt the spawn assembled before the order part existed: the new section stubbed out."""
    with monkeypatch.context() as mp:
        mp.setattr(MOD, "order_part_section", lambda *a, **k: [])
        return _prompt(argv)


def _without(brief_lines: "list[str]", part: str) -> str:
    head = {"place": "Place:", "what is missing": "What is missing:", "product": "Product:",
            "acceptance checks": "Acceptance checks:", "binding conditions": "Binding conditions:"}[part]
    return "\n".join(line for line in brief_lines if not line.startswith(head)) + "\n"


# --- registration ------------------------------------------------------------------------

def test_mutant_brief_order_part_unchecked_registered(monkeypatch):
    assert "brief_order_part_unchecked" in MUTANTS
    MUTANTS["brief_order_part_unchecked"](monkeypatch)
    assert brief_order.order_part_violations({}) == [], "the planted mutant finds no missing part"


# --- the stage's own declaration ---------------------------------------------------------

def test_stage_dispatch_refused_without_order_part(tmp_path):
    plan = _plan(tmp_path, _stage(size="declared_size = 400", conditions=None))
    rc, _out, err = _run(_argv(plan, stage=1))
    assert rc == 2
    assert "above the size line (the declaration of stage 1)" in err
    assert "what is missing" in err and "binding conditions" in err
    assert "'What is missing:'" in err, "the refusal names the headed section to add"


def test_under_threshold_stage_dispatches_without_check(tmp_path):
    plan = _plan(tmp_path, _stage(size="declared_size = 10\nexpected_minutes = 3", conditions=None))
    rc, out, _err = _run(_argv(plan, stage=1))
    assert rc == 0
    assert "## The order this stage carries" not in out


def test_stage_below_line_raised_by_size_flags_refused(tmp_path):
    plan = _plan(tmp_path, _stage(size="declared_size = 10\nexpected_minutes = 3"))
    assert _run(_argv(plan, stage=1))[0] == 0, "below the line without the flag"
    rc, _out, err = _run(_argv(plan, stage=1, extra=["--size-flags", "architectural"]))
    assert rc == 2
    assert "what is missing" in err
    assert "binding conditions" not in err, "the stage states its conditions itself"
    carried = _argv(plan, stage=1, constraints="What is missing: the line.",
                    extra=["--size-flags", "architectural"])
    assert _run(carried)[0] == 0


def test_override_cannot_lower_stage_declaration(tmp_path):
    plan = _plan(tmp_path, _stage(size="declared_size = 400"))
    for lowering in (["--declared-size", "0"], ["--declared-size", "10"]):
        rc, _out, err = _run(_argv(plan, stage=1, extra=lowering))
        assert rc == 2, lowering
        assert "the declaration of stage 1" in err


def test_new_form_stage_declaring_no_size_refused_without_order_part(tmp_path):
    plan = _plan(tmp_path, _stage(size="", conditions="binding_conditions = []"))
    rc, _out, err = _run(_argv(plan, stage=1))
    assert rc == 2 and "what is missing" in err
    assert _run(_argv(plan, stage=1, constraints="What is missing: the line."))[0] == 0


def test_old_form_plan_stage_keeps_todays_prompt(tmp_path, monkeypatch):
    plan = _plan(tmp_path, _stage(place=None, size="", conditions=None))
    baseline = _todays_prompt(_argv(plan, stage=1), monkeypatch)
    for extra in ([], ["--size-flags", "architectural"]):
        argv = _argv(plan, stage=1, extra=extra)
        rc, _out, err = _run(argv)
        assert rc == 0, err
        assert _prompt(argv) == baseline


def test_review_spawn_on_other_executor_stage_gets_todays_prompt(tmp_path, monkeypatch):
    plan = _plan(tmp_path, _stage(executor="spawn:developer", size="declared_size = 400"))
    for extra in ([], ["--declared-size", "0"]):
        argv = _argv(plan, kind="thinker", stage=1, extra=extra)
        assert _prompt(argv) == _todays_prompt(argv, monkeypatch), extra
    unscoped = _argv(plan, kind="thinker", extra=["--declared-size", "0"])
    assert _run(unscoped)[0] == 0


def test_binding_conditions_none_accepted_absent_refused(tmp_path):
    stated_none = _plan(tmp_path, _stage(conditions="binding_conditions = []"))
    carried = _argv(stated_none, stage=1, constraints="What is missing: x.")
    assert _run(carried)[0] == 0
    assert "Binding conditions:\nnone" in _prompt(carried)
    absent = _plan(tmp_path, _stage(conditions=None))
    rc, _out, err = _run(_argv(absent, stage=1, constraints="What is missing: x."))
    assert rc == 2 and "binding conditions" in err
    plain = _plain_brief(tmp_path)
    explicit_none = _argv(plain, constraints=FULL_BRIEF, extra=["--declared-size", "400"])
    assert _run(explicit_none)[0] == 0
    no_heading = _argv(plain, constraints=_without(FULL_BRIEF_LINES, "binding conditions"),
                       extra=["--declared-size", "400"])
    rc, _out, err = _run(no_heading)
    assert rc == 2 and "binding conditions" in err


@pytest.mark.parametrize("inherited", [
    pytest.param((), id="missing-row"),
    pytest.param(({"id": "B2", "text": "  "},), id="blank-text"),
])
def test_binding_conditions_read_from_description_and_how_kept(tmp_path, monkeypatch, inherited):
    from agentctl import cli_common

    rows = 'binding_conditions = [{id = "B1", text = "no push to trunk", set_by = "user"}]'
    sub_plan = ('[meta.sub_plan]\nstage = 1\n'
                'how_kept = [{condition = "B2", how = "no push verb is called"}]\n')
    plan = _plan(tmp_path, _stage(conditions=rows), meta_extra=sub_plan)
    argv = _argv(plan, stage=1, constraints="What is missing: x.\nBinding conditions: none")
    monkeypatch.setattr(MOD, "_spawn_session_state", lambda args: object())
    monkeypatch.setattr(cli_common, "inherited_binding_conditions", lambda state: inherited)
    rc, out, err = _run(argv)
    assert rc == 2, (out, err)
    assert "B2" in err and "Traceback" not in err
    assert "## The order this stage carries" not in out
    prompt_err = io.StringIO()
    with redirect_stderr(prompt_err), pytest.raises(ValueError, match="before assembling a prompt"):
        _prompt(argv)
    assert "inherited binding condition 'B2'" in prompt_err.getvalue()

    monkeypatch.setattr(cli_common, "inherited_binding_conditions",
                        lambda state: ({"id": "B2", "text": "no remote writes"},))
    rc, _out, err = _run(argv)
    assert rc == 0, err
    order = _prompt(argv).split("## The order this stage carries", 1)[1]
    assert "- B1: no push to trunk" in order
    assert "- B2 (inherited): no remote writes" in order


def test_binding_conditions_inherited_text_is_read_from_the_session(tmp_path, monkeypatch):
    sub_plan = ('[meta.sub_plan]\nstage = 1\n'
                'how_kept = [{condition = "B2", how = "no push verb is called"}]\n')
    plan = _plan(tmp_path, _stage(conditions="binding_conditions = []"), meta_extra=sub_plan)
    from agentctl import cli_common
    monkeypatch.setattr(MOD, "_spawn_session_state", lambda args: object())
    monkeypatch.setattr(cli_common, "inherited_binding_conditions",
                        lambda state: ({"id": "B2", "text": "no trunk push", "set_by": "user"},))
    prompt = _prompt(_argv(plan, stage=1, constraints="What is missing: x.",
                           extra=["--session", "s-1"]))
    assert "- B2 (inherited): no trunk push" in prompt

    monkeypatch.setattr(cli_common, "condition_decisions_in_store", lambda *_: [
        {"condition": "B2", "value": "changed", "version": 3, "new_text": "no remote writes"},
        {"condition": "B2", "value": "changed", "version": 2, "new_text": "no release push"},
    ])
    argv = _argv(plan, stage=1, constraints="What is missing: x.", extra=["--session", "s-1"])
    for inherited in (({"id": "B2", "text": "no trunk push"},), ()):
        monkeypatch.setattr(cli_common, "inherited_binding_conditions", lambda state: inherited)
        rc, _out, err = _run(argv)
        assert rc == 0, err
        order = _prompt(argv).split("## The order this stage carries", 1)[1]
        assert "- B2 (inherited): no remote writes" in order
        assert "no trunk push" not in order and "no release push" not in order


def test_inherited_condition_handoff_distinguishes_unreadable_and_empty_history(tmp_path, monkeypatch):
    from agentctl import cli_common

    sub_plan = ('[meta.sub_plan]\nstage = 1\n'
                'how_kept = [{condition = "B2", how = "check before dispatch"}]\n')
    plan = _plan(tmp_path, _stage(), meta_extra=sub_plan)
    argv = _argv(plan, stage=1, constraints="What is missing: x.", extra=["--session", "s-1"])
    original = "no trunk push"
    v2, v3 = "no release push", "no remote writes"
    monkeypatch.setattr(MOD, "_spawn_session_state", lambda args: object())
    monkeypatch.setattr(cli_common, "inherited_binding_conditions",
                        lambda state: ({"id": "B2", "text": original, "set_by": "user"},))

    def read_history(session, state_root):
        if isinstance(history, OSError):
            raise history
        return history

    monkeypatch.setattr(cli_common, "condition_decisions_in_store", read_history)
    history = OSError("setter history unavailable")
    rc, out, err = _run(argv)
    assert rc == 2, (out, err)
    assert "B2" in err and "Traceback" not in err
    assert "=== assembled prompt" not in out and original not in out

    history = []
    rc, out, err = _run(argv)
    assert rc == 0, err
    assert f"- B2 (inherited): {original}" in out

    history = [{"condition": "B2", "value": "changed", "version": 3, "new_text": v3},
               {"condition": "B2", "value": "changed", "version": 2, "new_text": v2}]
    rc, out, err = _run(argv)
    assert rc == 0, err
    assert f"- B2 (inherited): {v3}" in out
    assert original not in out and v2 not in out


# --- explicit inputs ---------------------------------------------------------------------

def test_undeclared_spawn_keeps_todays_prompt(tmp_path, monkeypatch):
    plan = _plain_brief(tmp_path)
    argv = _argv(plan)

    def unread():
        raise AssertionError("an undeclared spawn reads no threshold")

    monkeypatch.setattr(MOD, "Thresholds", unread)
    assert _prompt(argv) == _todays_prompt(argv, monkeypatch)
    assert _run(argv)[0] == 0


def test_explicit_zero_outside_stage_is_small(tmp_path, monkeypatch):
    plan = _plain_brief(tmp_path)
    for declared in ("0", "10"):
        argv = _argv(plan, extra=["--declared-size", declared])
        assert _prompt(argv) == _todays_prompt(argv, monkeypatch), declared
        assert _run(argv)[0] == 0
    refused = _run(_argv(plan, extra=["--declared-size", "400"]))
    assert refused[0] == 2 and "the explicit --declared-size / --size-flags" in refused[2]


@pytest.mark.parametrize("flag", sorted(brief_order.size_flag_names()))
def test_size_flags_each_alone_substantive(tmp_path, flag):
    plan = _plain_brief(tmp_path)
    rc, _out, err = _run(_argv(plan, extra=["--size-flags", flag]))
    assert rc == 2, flag
    assert "above the size line" in err
    carried = _argv(plan, constraints=FULL_BRIEF, extra=["--size-flags", flag])
    assert _run(carried)[0] == 0


def test_size_flags_alone_classed_on_zero_lines(tmp_path):
    plan = _plain_brief(tmp_path)
    for extra in (["--size-flags", "architectural"],
                  ["--declared-size", "0", "--size-flags", "architectural"]):
        assert _run(_argv(plan, extra=extra))[0] == 2, extra


@pytest.mark.parametrize("kind", KINDS)
def test_reviewer_above_threshold_refused_without_order_part(tmp_path, kind):
    plan = _plain_brief(tmp_path)
    extra = ["--declared-size", "400"]
    rc, _out, err = _run(_argv(plan, kind=kind, extra=extra))
    assert rc == 2 and "does not carry the order parts" in err, kind
    assert _run(_argv(plan, kind=kind, constraints=FULL_BRIEF, extra=extra))[0] == 0


def test_each_missing_order_part_refused(tmp_path):
    plan = _plain_brief(tmp_path)
    for part in PART_NAMES:
        argv = _argv(plan, constraints=_without(FULL_BRIEF_LINES, part), extra=["--declared-size", "400"])
        rc, _out, err = _run(argv)
        assert rc == 2, part
        listed = err.split("does not carry the order parts:", 1)[1].split(".", 1)[0]
        assert [n.strip() for n in listed.split(",")] == [part], (part, listed)
    blank = _argv(plan, constraints=FULL_BRIEF.replace("Product: the five-part check.", "Product:"),
                  extra=["--declared-size", "400"])
    assert _run(blank)[0] == 2, "a heading with no text is a missing part"


@pytest.mark.parametrize(('binding_section', 'expected_rc'), [
    pytest.param('', 2, id='absent'),
    pytest.param('Binding conditions:', 2, id='blank'),
    pytest.param('Binding conditions: none', 0, id='explicit-none'),
    pytest.param('Binding conditions:\nKeep the existing interface.', 0, id='multiline'),
])
def test_binding_conditions_end_at_the_source_boundary(tmp_path, binding_section, expected_rc):
    plan = _plain_brief(tmp_path)
    dossier = tmp_path / 'dossier.md'
    dossier.write_text('Place: the spawner.\nWhat is missing: a check.', encoding='utf-8')
    constraints = 'Product: a checked brief.\nAcceptance checks: refusals name the missing part.\n' + binding_section
    # _argv supplies the separate, unheaded --done-criterion 'tests green'.
    argv = _argv(plan, constraints=constraints,
                 extra=['--declared-size', '400', '--context-dossier', str(dossier)])
    rc, _out, err = _run(argv)
    assert rc == expected_rc, err
    if expected_rc == 2:
        assert 'does not carry the order parts: binding conditions.' in err


def test_brief_parts_are_read_from_dossier_and_done_criterion(tmp_path):
    plan = _plain_brief(tmp_path)
    dossier = tmp_path / "dossier.md"
    dossier.write_text("Place: the spawner.\nWhat is missing: the check.\n", encoding="utf-8")
    argv = _argv(plan, constraints="Product: the check.\nAcceptance checks: refused.\n"
                 "Binding conditions: none\n", extra=["--declared-size", "400", "--context-dossier",
                                                    str(dossier)])
    assert _run(argv)[0] == 0


def test_threshold_change_moves_line(tmp_path, monkeypatch):
    plan = _plan(tmp_path, _stage(size="declared_size = 80\nexpected_minutes = 3", conditions=None))
    argv = _argv(plan, stage=1)
    assert _run(argv)[0] == 2, "80 lines is above a 50-line line"
    monkeypatch.setattr(MOD, "Thresholds", lambda: LOOSE)
    assert _run(argv)[0] == 0, "and below a 500-line line"
    explicit = _argv(_plain_brief(tmp_path), extra=["--declared-size", "80"])
    assert _run(explicit)[0] == 0
    monkeypatch.setattr(MOD, "Thresholds", lambda: TIGHT)
    assert _run(explicit)[0] == 2


# --- the way on, the exempt flows and the failures of what is read ------------------------

def test_refusal_way_on_respawn_dispatches(tmp_path):
    stage_plan = _plan(tmp_path, _stage(conditions=None))
    argv = _argv(stage_plan, stage=1)
    rc, _out, err = _run(argv)
    assert rc == 2
    for heading in ("'Place:'", "'What is missing:'", "'Product:'", "'Acceptance checks:'",
                    "'Binding conditions:'"):
        assert heading in err
    way_on = _argv(stage_plan, stage=1, constraints="What is missing: x.\nBinding conditions: none")
    assert _run(way_on)[0] == 0
    plain = _plain_brief(tmp_path)
    explicit = _argv(plain, extra=["--declared-size", "400"])
    assert _run(explicit)[0] == 2
    assert "--declared-size 0" in _run(explicit)[2]
    small = _argv(plain, extra=["--declared-size", "0"])
    assert _run(small)[0] == 0


def test_prompt_only_and_dry_run_meet_the_refusal_and_the_way_on(tmp_path):
    plan = _plain_brief(tmp_path)
    argv = _argv(plan, extra=["--declared-size", "400"])
    with pytest.raises(ValueError):
        _prompt(argv)
    assert _run(argv)[0] == 2
    carried = _argv(plan, constraints=FULL_BRIEF, extra=["--declared-size", "400"])
    assert "Binding conditions: none" in _prompt(carried)
    assert _run(carried)[0] == 0


def test_dry_run_and_prompt_only_meet_the_refusal(tmp_path):
    plan = _plan(tmp_path, _stage(conditions=None))
    argv = _argv(plan, stage=1)
    rc, _out, err = _run(argv)
    assert rc == 2 and "does not carry the order parts" in err
    with pytest.raises(ValueError):
        _prompt(argv)


@pytest.mark.parametrize("source", ["stage", "architectural", "line-count"])
def test_required_classification_refuses_unreadable_thresholds(tmp_path, monkeypatch, source):
    def unreadable():
        raise OSError("no config.md")

    if source == "stage":
        argv = _argv(_plan(tmp_path, _stage()), stage=1, constraints=FULL_BRIEF)
    else:
        extra = ["--size-flags", "architectural"] if source == "architectural" else ["--declared-size", "400"]
        argv = _argv(_plain_brief(tmp_path), constraints=FULL_BRIEF, extra=extra)
    with monkeypatch.context() as mp:
        # A missing constant fails on access, after the config object has been constructed.
        mp.setattr(MOD, "Thresholds", (lambda: Thresholds({})) if source == "line-count" else unreadable)
        rc, out, err = _run(argv)
        assert rc == 2, (out, err)
        assert "config.md" in err and "threshold" in err.lower() and "restore" in err.lower(), err
        assert "Traceback" not in err and "=== assembled prompt" not in out
    rc, _out, err = _run(argv)
    assert rc == 0, err


@pytest.mark.parametrize("session_state", ["absent", "unreadable"])
def test_known_inherited_condition_requires_text_from_own_session(tmp_path, monkeypatch, session_state):
    sub_plan = ('[meta.sub_plan]\nstage = 1\n'
                'how_kept = [{condition = "B2", how = "no push verb is called"}]\n')
    plan = _plan(tmp_path, _stage(conditions="binding_conditions = []"), meta_extra=sub_plan)
    monkeypatch.setenv(MOD.OWN_SESSION_ENV, "own")
    if session_state == "unreadable":
        (tmp_path / "state" / "own.json").write_text("{not json", encoding="utf-8")
    rc, out, err = _run(_argv(plan, stage=1, constraints=FULL_BRIEF))
    assert rc == 2, (out, err)
    assert "inherited binding condition 'B2' has no current text" in err
    assert "Traceback" not in err and "=== assembled prompt" not in out


def test_launches_with_a_fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    plan = _plan(tmp_path, _stage(conditions="binding_conditions = []"))
    assert _run(_argv(plan, stage=1, constraints="What is missing: x."))[0] == 0


def test_unreadable_condition_session_stops_spawn_readably(tmp_path):
    plan = _plan(tmp_path, _stage(size="declared_size = 10\nexpected_minutes = 3"))
    (tmp_path / "state" / "broken.json").write_text("{not json", encoding="utf-8")
    argv = _argv(plan, stage=1, extra=["--condition-session", "broken"])
    rc, _out, err = _run(argv)
    assert rc == 2
    assert "the session named by --condition-session ('broken') does not read" in err
    assert "Traceback" not in err
    named_ok = _argv(plan, stage=1, extra=["--condition-session", "no-such-session"])
    assert _run(named_ok)[0] == 0, "a named session with no state on record is the plan as written"
    with pytest.raises(ValueError, match="'broken'"):
        MOD.site_condition_decisions(SimpleNamespace(
            condition_session="broken", state_root=tmp_path / "state", session=None))


def test_own_session_unreadable_state_keeps_launching(tmp_path, monkeypatch):
    (tmp_path / "state" / "own.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setenv(MOD.OWN_SESSION_ENV, "own")
    plan = _plan(tmp_path, _stage(size="declared_size = 10\nexpected_minutes = 3"))
    rc, _out, err = _run(_argv(plan, stage=1))
    assert rc == 0
    assert "the session's state does not read" in err


# --- the session's class: handed planning --------------------------------------------------

BESIDE = (
    '\n[[meta.order.binding_conditions]]\nid = "B1"\ntext = "no change to the release branch"\n'
    'set_by = "user"\n'
    '\n[[meta.order.method_ideas]]\nid = "M1"\ntext = "tag from a cron job"\nverdict = "reject"\n'
    'critique = "tags a commit nobody asked for"\n'
    '\n[[meta.order.means_conditions]]\nid = "E1"\ntext = "the command runs on the build host"\n'
)
SECOND_CONDITION = (
    '\n[[meta.order.binding_conditions]]\nid = "B2"\ntext = "tag only from the build host"\n'
    'set_by = "user"\n'
    'objection = { text = "the build host is often down", raised_by = "agent" }\n'
)
CHECKS_BLOCK = ('\n[[meta.order.customer_side.checks]]\n'
                'id = "A1"\nkind = "direct"\ntext = "the command tags a release"\n')
PLANNING_HEAD = "## The order this planning carries"
MATERIAL_HEAD = "## The agreed order, handed as the material of this planning"
BESIDE_HEAD = "### Beside the order"
R15_PRODUCT = 'the plan with its sub-plans, estimates and resources'
R15_CHECKS = "the customer's agreement or approval as the direct check, the review as a mediated one"


def _agreed_session(tmp_path: Path, *, session: str = "parent", sides: str = SIDES + BESIDE,
                    weight: "str | None" = "SUBSTANTIVE", two_sided: bool = True,
                    revised_requirement: "str | None" = None, name: str = "draft.toml",
                    decisions: "dict[str, str] | None" = None) -> SessionState:
    """A session whose state holds an agreed order, hand-built beside `order-agree` (which needs
    a user's answer): the draft in `tmp_path`, the agreement record (with the user's keep/drop
    decision on each binding condition, `decisions` over a default of keep) and the records beside
    the order as `order-agree` and `order-executor-revise` write them."""
    draft = _draft(tmp_path, name=name, sides=sides, omit=() if two_sided else ("customer_side",))
    doc = plan_mod.load_order_draft(draft)[0]
    beside = cli_order.beside_records(doc)
    state = SessionState(session_id=session, task_id="t", weight_class=weight)
    digest = plan_mod.understanding_digest(doc)
    state.order_agreement = OrderAgreement(
        understanding_sha256=digest, parts={}, draft_path=str(draft), at=0.0,
        customer_side_agreed=two_sided, binding_conditions=beside["binding_conditions"],
        executor_side_sha256=plan_mod.executor_side_digest(doc),
        binding_decisions=[{"id": b["id"], "decision": (decisions or {}).get(b["id"], "keep"),
                            "decided_by": "user"} for b in beside["binding_conditions"]],
        planning_budget=beside["planning_budget"])
    state.order_draft_path = str(draft)
    state.order_beside = beside
    if revised_requirement is not None:
        revised = _draft(tmp_path, name="revised.toml", sides=sides, replace={
            "requirements": _LINES["requirements"].replace("tagged by a command", revised_requirement)})
        revised_doc = plan_mod.load_order_draft(revised)[0]
        state.executor_side_revisions.append({
            "plan": str(revised), "agreed_understanding_sha256": digest,
            "executor_side_sha256": plan_mod.executor_side_digest(revised_doc)})
        state.order_draft_path = str(revised)
        state.order_beside = cli_order.beside_records(revised_doc)
    FileStateStore(tmp_path / "state").save(state)
    return state


def _spawn_naming(tmp_path: Path, *, kind: str = "developer", declared: "str | None" = "5",
                  session: "str | None" = "parent", flags: "str | None" = None,
                  stage: "int | None" = None, plan: "Path | None" = None, constraints: str = "",
                  extra: "list[str] | None" = None) -> list[str]:
    more = list(extra or [])
    if session is not None:
        more += ["--session", session]
    if declared is not None:
        more += ["--declared-size", declared]
    if flags is not None:
        more += ["--size-flags", flags]
    return _argv(plan or _plain_brief(tmp_path), kind=kind, stage=stage, constraints=constraints,
                 extra=more)


def _planning_part(prompt: str) -> str:
    return prompt.split(PLANNING_HEAD, 1)[1].split(MATERIAL_HEAD, 1)[0]


def _material(prompt: str) -> str:
    return prompt.split(MATERIAL_HEAD, 1)[1].split("\n## ", 1)[0]


def _named_state_reads(monkeypatch) -> list:
    """The sessions the spawn tried to read as the one it serves."""
    calls: list = []
    real = MOD._named_session_state
    monkeypatch.setattr(MOD, "_named_session_state",
                        lambda args: (calls.append(args.session) if args.session else None) or real(args))
    return calls


def test_mutant_dispatch_size_unpassed_registered(tmp_path, monkeypatch):
    assert "dispatch_size_unpassed" in MUTANTS
    stage = plan_mod.load_plan(_plan(tmp_path, _stage(size="declared_size = 400")), strict=False).stages[0]
    kwargs = dict(stage=stage, declared_size=None, size_flags=(), thr=TIGHT)
    assert brief_order.resolve_size(**kwargs).above, "the stage's own declaration puts it above the line"
    assert brief_order.resolve_size(**{**kwargs, "stage": None}, session_above=True).above
    MUTANTS["dispatch_size_unpassed"](monkeypatch)
    assert not brief_order.resolve_size(**kwargs).above, "the planted mutant ignores the stage's declaration"
    assert not brief_order.resolve_size(**{**kwargs, "stage": None}, session_above=True).above, \
        "the planted mutant ignores the session's class"
    assert brief_order.resolve_size(**{**kwargs, "stage": None, "declared_size": 400}).above, \
        "the planted mutant still reads the explicit inputs"


def test_session_case_precedence(tmp_path, monkeypatch):
    _agreed_session(tmp_path)
    plan = _plan(tmp_path, _stage(executor="spawn:developer", size="declared_size = 400"))

    # (1) a stage the spawn does not execute, an explicit zero: today's prompt, no session read
    reads = _named_state_reads(monkeypatch)
    argv = _spawn_naming(tmp_path, kind="thinker", declared="0", stage=1, plan=plan)
    assert _prompt(argv) == _todays_prompt(argv, monkeypatch)
    assert _run(argv)[0] == 0

    # (2) the same spawn declared above the line: case (3), refused without the five sections
    declared = _spawn_naming(tmp_path, kind="thinker", declared="400", stage=1, plan=plan)
    rc, out, err = _run(declared)
    assert rc == 2 and "does not carry the order parts" in err and "explicit" in err, (out, err)
    assert "Traceback" not in err
    with_sections = _spawn_naming(tmp_path, kind="thinker", declared="400", stage=1, plan=plan,
                                  constraints=FULL_BRIEF)
    rc, _out, err = _run(with_sections)
    assert rc == 0, err
    assert PLANNING_HEAD not in _prompt(with_sections), "a --stage-index spawn is never case (2)"

    # (3) a session, no stage, an explicit zero and no flag: today's prompt
    zero = _spawn_naming(tmp_path, declared="0")
    assert _prompt(zero) == _todays_prompt(zero, monkeypatch)

    # (4) neither stage nor session, declared above the line: refused without the sections
    unnamed = _spawn_naming(tmp_path, declared="400", session=None)
    rc, _out, err = _run(unnamed)
    assert rc == 2 and "does not carry the order parts" in err
    assert _run(_spawn_naming(tmp_path, declared="400", session=None, constraints=FULL_BRIEF))[0] == 0
    assert reads == [], "none of these four spawns takes the session case, so none reads a session"


def test_session_with_declared_size_zero_and_no_flag_is_small(tmp_path, monkeypatch):
    _agreed_session(tmp_path)
    reads = _named_state_reads(monkeypatch)
    for kind in KINDS:
        argv = _spawn_naming(tmp_path, kind=kind, declared="0")
        assert _prompt(argv) == _todays_prompt(argv, monkeypatch), kind
        assert _run(argv)[0] == 0
    assert reads == [], "an explicit zero never meets the session case"
    flagged = _spawn_naming(tmp_path, declared="0", flags="architectural")
    assert PLANNING_HEAD in _prompt(flagged), "a flag beside the zero is a declaration the case reads"
    assert reads == ["parent"]


def test_stage_index_spawn_never_decided_by_session_case(tmp_path, monkeypatch):
    _agreed_session(tmp_path)
    plan = _plan(tmp_path, _stage(size="declared_size = 10\nexpected_minutes = 3"))
    reads = _named_state_reads(monkeypatch)
    for kind in ("developer", "thinker"):
        argv = _spawn_naming(tmp_path, kind=kind, declared="5", stage=1, plan=plan)
        prompt = _prompt(argv)
        assert PLANNING_HEAD not in prompt, kind
        assert prompt == _todays_prompt(argv, monkeypatch), kind
    flagged = _spawn_naming(tmp_path, declared="5", flags="architectural", stage=1, plan=plan,
                            constraints=FULL_BRIEF)
    assert PLANNING_HEAD not in _prompt(flagged), "the stage's judgment, raised by a flag, still is no session case"
    assert reads == []


@pytest.mark.parametrize("source", ["claude-code", "own-contour"])
def test_env_session_keeps_todays_prompt(tmp_path, monkeypatch, source):
    _agreed_session(tmp_path, session="envsess")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID" if source == "claude-code" else MOD.OWN_SESSION_ENV,
                       "envsess")
    reads = _named_state_reads(monkeypatch)
    small = _spawn_naming(tmp_path, declared="5", session=None)
    assert _prompt(small) == _todays_prompt(small, monkeypatch)
    big = _spawn_naming(tmp_path, declared="400", session=None)
    rc, _out, err = _run(big)
    assert rc == 2 and "does not carry the order parts" in err, "case (3): refused without the sections"
    with_sections = _spawn_naming(tmp_path, declared="400", session=None, constraints=FULL_BRIEF)
    assert _run(with_sections)[0] == 0
    assert PLANNING_HEAD not in _prompt(with_sections)
    assert reads == []


@pytest.mark.parametrize("kind", ["developer", "tech-writer", "thinker", "planner"])
def test_consult_naming_session_keeps_todays_prompt(tmp_path, monkeypatch, kind):
    _agreed_session(tmp_path)
    reads = _named_state_reads(monkeypatch)
    for declared in (None, "0"):
        argv = _spawn_naming(tmp_path, kind=kind, declared=declared)
        assert _prompt(argv) == _todays_prompt(argv, monkeypatch), (kind, declared)
        rc, _out, err = _run(argv)
        assert rc == 0, err
    assert reads == [], "a consult declaring nothing, or zero, reads no session"


def test_role_never_decides(tmp_path):
    _agreed_session(tmp_path)
    sections = {}
    for kind in KINDS:
        prompt = _prompt(_spawn_naming(tmp_path, kind=kind, declared="5"))
        sections[kind] = (_planning_part(prompt), _material(prompt))
    assert len(set(sections.values())) == 1, "the same session and declaration give every role the same order"
    for kind in KINDS:
        assert PLANNING_HEAD not in _prompt(_spawn_naming(tmp_path, kind=kind, declared="0")), kind


def test_handed_planning_refused_without_order_part(tmp_path, monkeypatch):
    # a complete agreed order with one binding_condition record: dispatched with planning's own order
    _agreed_session(tmp_path)
    argv = _spawn_naming(tmp_path, declared="5")
    rc, _out, err = _run(argv)
    assert rc == 0, err
    part = _planning_part(_prompt(argv))
    product = part.split("Product:", 1)[1].split("Acceptance checks:", 1)[0]
    checks = part.split("Acceptance checks:", 1)[1].split("Binding conditions:", 1)[0]
    assert R15_PRODUCT in product and "R15" in product
    assert R15_CHECKS in checks and "R15" in checks
    assert "agreed order" in part.split("What is missing:", 1)[0], "the place names the agreed order"
    assert "- B1 (set by user): no change to the release branch" in part.split("Binding conditions:", 1)[1]

    # an agreed new-form order with no binding_condition record: an explicit none
    _agreed_session(tmp_path, session="nobind", sides=SIDES)
    none_argv = _spawn_naming(tmp_path, declared="5", session="nobind")
    none_part = _planning_part(_prompt(none_argv))
    assert none_part.split("Binding conditions:", 1)[1].split("### Estimate", 1)[0].strip() == "none"

    # an agreed order that lacks a part: hand-built (order-submit would have refused the draft)
    broken = SIDES.replace(CHECKS_BLOCK, "")
    assert broken != SIDES
    _agreed_session(tmp_path, session="broken", sides=broken + BESIDE)
    refused = _spawn_naming(tmp_path, declared="5", session="broken")
    rc, out, err = _run(refused)
    assert rc == 2, (out, err)
    assert "acceptance check" in err and "session broken" in err, err
    assert "Traceback" not in err and "=== assembled prompt" not in out
    with pytest.raises(ValueError, match="refused these arguments"):
        _prompt(refused)

    # the ways on named by the refusal, walked: repair the order, then spawn again
    assert "order-executor-revise" in err and "order-submit" in err and "--declared-size 0" in err
    _agreed_session(tmp_path, session="broken", sides=SIDES + BESIDE)
    repaired = _spawn_naming(tmp_path, declared="5", session="broken")
    assert _run(repaired)[0] == 0 and PLANNING_HEAD in _prompt(repaired)
    # ... or say the work is small
    _agreed_session(tmp_path, session="broken", sides=broken + BESIDE)
    small = _spawn_naming(tmp_path, declared="0", session="broken")
    assert _prompt(small) == _todays_prompt(small, monkeypatch) and _run(small)[0] == 0
    # ... or hand the work without the session case, carrying the five sections
    unnamed = _spawn_naming(tmp_path, declared="400", session=None, constraints=FULL_BRIEF)
    assert _run(unnamed)[0] == 0 and PLANNING_HEAD not in _prompt(unnamed)


@pytest.mark.parametrize("lacking", ["step", "missing", "product", "checks"])
def test_handed_planning_each_missing_customer_part_refused(tmp_path, lacking):
    lines = {"step": 'step = "cutting a release"\n', "missing": 'missing = "a command that tags the release"\n',
             "product": 'product = "the release command"\n', "checks": CHECKS_BLOCK}
    sides = SIDES.replace(lines[lacking], "")
    assert sides != SIDES
    _agreed_session(tmp_path, sides=sides)
    rc, out, err = _run(_spawn_naming(tmp_path, declared="5"))
    assert rc == 2 and "=== assembled prompt" not in out and "Traceback" not in err
    assert "customer_side" in err and ("acceptance check" if lacking == "checks" else repr(lacking)) in err


def test_handed_planning_unreadable_draft_refused_readably(tmp_path):
    state = _agreed_session(tmp_path)
    Path(state.order_agreement.draft_path).write_text("[meta\n", encoding="utf-8")
    rc, out, err = _run(_spawn_naming(tmp_path, declared="5"))
    assert rc == 2 and "does not read" in err and "order-submit" in err
    assert "Traceback" not in err and "=== assembled prompt" not in out
    Path(state.order_agreement.draft_path).unlink()
    rc, _out, err = _run(_spawn_naming(tmp_path, declared="5"))
    assert rc == 2 and "does not read" in err and "Traceback" not in err


def test_handed_planning_material_is_whole_order(tmp_path):
    _agreed_session(tmp_path, revised_requirement="tagged by one command")
    prompt = _prompt(_spawn_naming(tmp_path, declared="5"))
    material = _material(prompt)
    outside_beside, beside = material.split(BESIDE_HEAD, 1)

    assert "cutting a release" in outside_beside, "the customer side's step"
    assert "the command tags a release" in outside_beside and "A1" in outside_beside, "its acceptance check"
    assert "releases are tagged by one command" in outside_beside, "the revised requirement"
    assert "releases are tagged by a command" not in material, "not the requirement before its revision"
    assert "tag releases automatically" in outside_beside and "[adopt]" in outside_beside, "the proposal and verdict"
    assert "no new dependency" in outside_beside, "the condition on the product"
    assert "B1" in outside_beside and "no change to the release branch" in outside_beside, "the binding condition"
    assert "tag from a cron job" in beside and "[reject]" in beside, "the method idea with its verdict"
    assert "the command runs on the build host" in beside, "the condition on the means"
    for text in ("tag from a cron job", "the command runs on the build host"):
        assert text not in outside_beside and text not in _planning_part(prompt), \
            "the records beside the order stay in their own section"


def test_handed_planning_binding_conditions_carry_current_text(tmp_path, monkeypatch):
    _agreed_session(tmp_path)
    monkeypatch.setattr(cli_common, "condition_decisions_in_store", lambda *_: [
        {"condition": "B1", "value": "changed", "version": 2, "new_text": "no change to any branch"}])
    prompt = _prompt(_spawn_naming(tmp_path, declared="5"))
    assert "- B1 (set by user): no change to any branch" in _planning_part(prompt)
    assert "no change to the release branch" not in prompt


def test_handed_planning_dropped_binding_condition_not_handed(tmp_path):
    _agreed_session(tmp_path, sides=SIDES + BESIDE + SECOND_CONDITION, decisions={"B1": "drop"})
    prompt = _prompt(_spawn_naming(tmp_path, declared="5"))
    material = _material(prompt)
    assert "B1" not in prompt.split("### Beside the order", 1)[0], "the dropped condition is in no section"
    assert "no change to the release branch" not in prompt
    planning_bindings = _planning_part(prompt).split("Binding conditions:", 1)[1]
    assert "- B2 (set by user): tag only from the build host" in planning_bindings, "the kept one stays"
    assert "- B2 (set by user): tag only from the build host" in material
    assert "the user kept the condition" in planning_bindings, "its objection is shown with the decision"
    assert "the build host is often down" in planning_bindings


def test_handed_planning_every_condition_dropped_reads_none(tmp_path):
    _agreed_session(tmp_path, decisions={"B1": "drop"})
    part = _planning_part(_prompt(_spawn_naming(tmp_path, declared="5")))
    assert part.split("Binding conditions:", 1)[1].split("### Estimate", 1)[0].strip() == "none"


def test_binding_row_without_recorded_decision_says_so():
    row = {"id": "B2", "text": "t", "set_by": "user", "objection": {"text": "o", "raised_by": "agent"}}
    assert "no user decision on it is recorded" in brief_order._binding_rows([row])[0]
    assert "the user kept the condition" in brief_order._binding_rows([row], {"B2"})[0]


def test_agreed_and_replan_readers_share_one_kept_set(tmp_path):
    state = _agreed_session(tmp_path, sides=SIDES + BESIDE + SECOND_CONDITION, decisions={"B1": "drop"})
    kept = gates.kept_agreed_conditions(state.order_agreement)
    assert [c["id"] for c in kept] == ["B2"]
    assert cli_replan._root_order_conditions(state) == kept
    assert gates.kept_agreed_conditions(None) == ()


def test_handed_planning_shows_the_agreed_planning_budget(tmp_path):
    _agreed_session(tmp_path)
    part = _planning_part(_prompt(_spawn_naming(tmp_path, declared="5")))
    assert ("Planning budget (agreed with the order): 12 active minutes; 4.5 USD. "
            "Derivation: one reviewed plan of a few stages") in part.split("### Estimate of this planning", 1)[1]
    state = _agreed_session(tmp_path, session="nobudget")
    state.order_agreement.planning_budget = None
    FileStateStore(tmp_path / "state").save(state)
    none_part = _planning_part(_prompt(_spawn_naming(tmp_path, declared="5", session="nobudget")))
    assert "Planning budget: none recorded with the agreed order." in none_part


def test_handed_planning_customer_side_drift_refused_with_ways_on(tmp_path):
    state = _agreed_session(tmp_path)
    draft = Path(state.order_agreement.draft_path)
    agreed_text = draft.read_text(encoding="utf-8")
    draft.write_text(agreed_text.replace("cutting a release", "cutting a release by hand"), encoding="utf-8")
    argv = _spawn_naming(tmp_path, declared="5")
    rc, out, err = _run(argv)
    assert rc == 2 and "no longer carries the customer side the user agreed" in err, err
    assert "order-submit" in err and "restored to the agreed text" in err
    assert "Traceback" not in err and "=== assembled prompt" not in out
    with pytest.raises(ValueError, match="refused these arguments"):
        _prompt(argv)

    # way on: restore the agreed text
    draft.write_text(agreed_text, encoding="utf-8")
    assert _run(argv)[0] == 0 and PLANNING_HEAD in _prompt(argv)
    # way on: agree the edited text (order-submit and order-agree record it as the agreement)
    _agreed_session(tmp_path, sides=SIDES.replace("cutting a release", "cutting a release by hand") + BESIDE)
    assert _run(argv)[0] == 0 and "cutting a release by hand" in _material(_prompt(argv))


def test_handed_planning_unrecorded_executor_side_edit_refused(tmp_path):
    state = _agreed_session(tmp_path)
    draft = Path(state.order_agreement.draft_path)
    agreed_text = draft.read_text(encoding="utf-8")
    draft.write_text(agreed_text.replace("tagged by a command", "tagged by a robot"), encoding="utf-8")
    argv = _spawn_naming(tmp_path, declared="5")
    rc, out, err = _run(argv)
    assert rc == 2 and "executor side that no order-executor-revise recorded" in err, err
    assert "Traceback" not in err and "=== assembled prompt" not in out
    assert "order-executor-revise" in err

    # way on: the revision is recorded (what order-executor-revise writes), then the spawn launches
    edited = plan_mod.load_order_draft(str(draft))[0]
    state.executor_side_revisions.append({
        "plan": str(draft), "agreed_understanding_sha256": state.order_agreement.understanding_sha256,
        "executor_side_sha256": plan_mod.executor_side_digest(edited)})
    FileStateStore(tmp_path / "state").save(state)
    assert _run(argv)[0] == 0 and "tagged by a robot" in _material(_prompt(argv))

    # a revised draft edited again after its record is drift too
    draft.write_text(agreed_text.replace("tagged by a command", "tagged by a drone"), encoding="utf-8")
    assert _run(argv)[0] == 2


def test_handed_planning_executor_revise_way_on_driven_through_the_verbs(ostore, tmp_path, monkeypatch):
    """The refusal's way on, walked with the real verbs: `order-agree` (a user's marked answer)
    agrees the order, an executor-side edit of the agreed draft is refused at the spawn, and
    `order-executor-revise` records it, after which the spawn launches and hands the edited text."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agentctl-test-session")
    draft = _agree_two_sided(ostore, tmp_path)
    agreed_text = draft.read_text(encoding="utf-8")
    argv = _spawn_naming(tmp_path, declared="5", session=SESSION, extra=["--state-root", str(ostore.root)])
    assert _run(argv)[0] == 0 and "tagged by a command" in _material(_prompt(argv))

    draft.write_text(agreed_text.replace("tagged by a command", "tagged by a robot"), encoding="utf-8")
    rc, _out, err = _run(argv)
    assert rc == 2 and "executor side that no order-executor-revise recorded" in err, err

    recorded = _revise(ostore, draft)
    assert recorded.ok, recorded.detail
    assert len(ostore.load(SESSION).executor_side_revisions) == 1
    assert _run(argv)[0] == 0 and "tagged by a robot" in _material(_prompt(argv))

    draft.write_text(agreed_text.replace("tagged by a command", "tagged by a drone"), encoding="utf-8")
    assert _run(argv)[0] == 2, "an edit after the record is drift again"
    assert _revise(ostore, draft).ok
    assert _run(argv)[0] == 0 and "tagged by a drone" in _material(_prompt(argv))


def test_handed_planning_beside_records_come_from_the_agreed_draft(tmp_path):
    state = _agreed_session(tmp_path)
    later = _draft(tmp_path, name="later.toml", sides=(SIDES + BESIDE).replace(
        "tag from a cron job", "tag from a webhook").replace(
        "the command runs on the build host", "the command runs anywhere"))
    state.order_beside = cli_order.beside_records(plan_mod.load_order_draft(later)[0])
    state.order_draft_path = str(later)
    FileStateStore(tmp_path / "state").save(state)
    beside = _material(_prompt(_spawn_naming(tmp_path, declared="5"))).split(BESIDE_HEAD, 1)[1]
    assert "tag from a cron job" in beside and "the command runs on the build host" in beside
    assert "tag from a webhook" not in beside and "the command runs anywhere" not in beside


def test_handed_planning_old_form_order_keeps_todays_prompt(tmp_path, monkeypatch):
    _agreed_session(tmp_path, two_sided=False)
    for extra in ({"declared": "5"}, {"declared": "400"}, {"declared": None, "flags": "architectural"}):
        argv = _spawn_naming(tmp_path, **extra)
        assert _prompt(argv) == _todays_prompt(argv, monkeypatch), extra
        rc, _out, err = _run(argv)
        assert rc == 0, err
        assert "does not carry the order parts" not in err


def test_handed_understanding_refused_without_sections(tmp_path):
    state = SessionState(session_id="early", task_id="t", weight_class="SUBSTANTIVE")
    FileStateStore(tmp_path / "state").save(state)
    for extra in ({"declared": "400"}, {"declared": None, "flags": "architectural"}):
        for part in PART_NAMES:
            argv = _spawn_naming(tmp_path, session="early", constraints=_without(FULL_BRIEF_LINES, part), **extra)
            rc, out, err = _run(argv)
            assert rc == 2, (extra, part, err)
            assert part in err and "does not carry the order parts" in err
            assert "Traceback" not in err and "=== assembled prompt" not in out
        no_sections = _spawn_naming(tmp_path, session="early", **extra)
        assert _run(no_sections)[0] == 2


def test_handed_understanding_with_sections_dispatched(tmp_path):
    state = SessionState(session_id="early", task_id="t", weight_class="SUBSTANTIVE")
    FileStateStore(tmp_path / "state").save(state)
    for extra in ({"declared": "400"}, {"declared": None, "flags": "architectural"}):
        argv = _spawn_naming(tmp_path, session="early", constraints=FULL_BRIEF, **extra)
        rc, _out, err = _run(argv)
        assert rc == 0, err
        prompt = _prompt(argv)
        assert "Product: the five-part check." in prompt
        assert PLANNING_HEAD not in prompt, "no agreed order yet: no planning order is handed"


@pytest.mark.parametrize("state_file", ["absent", "unreadable"])
def test_unreadable_session_state_spawn_launches(tmp_path, monkeypatch, state_file):
    if state_file == "unreadable":
        (tmp_path / "state" / "ghost.json").write_text("{not json", encoding="utf-8")
    small = _spawn_naming(tmp_path, declared="5", session="ghost")
    assert _prompt(small) == _todays_prompt(small, monkeypatch)
    assert _run(small)[0] == 0
    big = _spawn_naming(tmp_path, declared="400", session="ghost", constraints=FULL_BRIEF)
    rc, _out, err = _run(big)
    assert rc == 0, err
    assert PLANNING_HEAD not in _prompt(big), "an unreadable session leaves the spawn to its explicit inputs"
    rc, out, err = _run(_spawn_naming(tmp_path, declared="400", session="ghost"))
    assert rc == 2 and "does not carry the order parts" in err and "Traceback" not in err
    assert "=== assembled prompt" not in out
    monkeypatch.setenv("HOME", str(tmp_path / "no-home"))
    assert _run(small)[0] == 0


def test_session_case_decided_by_shared_predicate(tmp_path, monkeypatch):
    _agreed_session(tmp_path, weight="SMALL_CHANGE")
    calls: list = []
    answers = {"value": True}
    real = classify.above_threshold

    def spy(declared_size, flags, expected_minutes, thr):
        calls.append((declared_size, tuple(flags), expected_minutes))
        return answers["value"]

    monkeypatch.setattr(classify, "above_threshold", spy)
    argv = _spawn_naming(tmp_path, declared="5")
    assert PLANNING_HEAD in _prompt(argv)
    assert calls == [(5, (), None)], "the declaration is judged by classify.above_threshold"
    answers["value"] = False
    assert _prompt(argv) == _todays_prompt(argv, monkeypatch)

    monkeypatch.setattr(classify, "above_threshold", real)
    assert PLANNING_HEAD in _prompt(_spawn_naming(tmp_path, declared="400")), "above the configured line"
    assert PLANNING_HEAD not in _prompt(_spawn_naming(tmp_path, declared="5")), "below it, on a small session"
    with monkeypatch.context() as mp:
        mp.setattr(MOD, "Thresholds", lambda: LOOSE)
        assert PLANNING_HEAD not in _prompt(_spawn_naming(tmp_path, declared="400")), "a threshold change moves it"
    _agreed_session(tmp_path, session="big", weight="SUBSTANTIVE")
    assert PLANNING_HEAD in _prompt(_spawn_naming(tmp_path, declared="5", session="big")), \
        "the class of the task served is never lowered by the declaration"


def test_handed_planning_refuses_unreadable_thresholds(tmp_path, monkeypatch):
    _agreed_session(tmp_path)

    def unreadable():
        raise OSError("no config.md")

    argv = _spawn_naming(tmp_path, declared="5")
    with monkeypatch.context() as mp:
        mp.setattr(MOD, "Thresholds", unreadable)
        rc, out, err = _run(argv)
    assert rc == 2 and "config.md" in err and "restore" in err.lower()
    assert "Traceback" not in err and "=== assembled prompt" not in out
    assert _run(argv)[0] == 0


def test_handed_planning_meets_prompt_only_and_dry_run(tmp_path):
    _agreed_session(tmp_path)
    argv = _spawn_naming(tmp_path, declared="5")
    rc, out, err = _run(argv)
    assert rc == 0, err
    assert PLANNING_HEAD in out and MATERIAL_HEAD in out
    assert PLANNING_HEAD in _prompt(argv)
    _agreed_session(tmp_path, session="broken", sides=SIDES.replace(CHECKS_BLOCK, ""))
    refused = _spawn_naming(tmp_path, declared="5", session="broken")
    assert _run(refused)[0] == 2
    with pytest.raises(ValueError):
        _prompt(refused)


def test_handed_planning_is_one_session_case_for_every_flag(tmp_path):
    _agreed_session(tmp_path, weight="SMALL_CHANGE")
    for flag in sorted(brief_order.size_flag_names()):
        assert PLANNING_HEAD in _prompt(_spawn_naming(tmp_path, declared=None, flags=flag)), flag


# --- the review spawn ---------------------------------------------------------------------

def test_review_command_passes_declared_size(tmp_path):
    args = SimpleNamespace(model=None, complexity="medium")
    argv = PLAN_REVIEW.build_spawn_argv(args, "1-2", str(tmp_path / "plan.toml"), dry_run=False)
    assert argv[argv.index("--declared-size") + 1] == "0"
    assert "--size-flags" not in argv
    assert MOD.build_parser().parse_args(argv).declared_size == 0


def test_review_spawn_prompt_is_todays_prompt(tmp_path, monkeypatch):
    plan = FIXTURES.parent / "plan_two_stage.toml"
    args = SimpleNamespace(model=None, complexity="medium")
    argv = PLAN_REVIEW.build_spawn_argv(args, "2-1", str(plan), dry_run=True)
    argv += ["--state-root", str(tmp_path / "state"), "--view-root", str(tmp_path / "views")]
    rc, _out, err = _run([a for a in argv if a != "--dry-run"])
    assert rc == 0, err
    assert "does not carry the order parts" not in err


def test_review_suggestion_in_cli_review_carries_declared_size():
    text = (Path(__file__).resolve().parent.parent / "agentctl" / "cli_review.py").read_text(encoding="utf-8")
    assert "--declared-size 0" in text


# --- the parser and the plan ---------------------------------------------------------------

@pytest.mark.parametrize("bad", [["--declared-size", "-1"], ["--declared-size", "many"],
                                 ["--size-flags", "enormous"]])
def test_parser_refuses_a_malformed_size(tmp_path, bad):
    with pytest.raises(SystemExit) as exc:
        MOD.build_parser().parse_args(_argv(_plain_brief(tmp_path), extra=bad))
    assert exc.value.code == 2


def test_parser_reads_a_flag_list(tmp_path):
    parsed = MOD.build_parser().parse_args(
        _argv(_plain_brief(tmp_path), extra=["--size-flags", "architectural,new dependency"]))
    assert parsed.size_flags == ["architectural", "new dependency"]


def test_new_form_plan_with_size_fields_submits():
    from test_stage_order_subplan import _new_form, _problems

    plain = _problems(_new_form())
    sized = _problems(_new_form({"declared_size": 120, "size_flags": ["architectural"],
                                 "expected_minutes": 45}))
    assert sized == plain
    assert not [p for p in sized if "size" in p or "minutes" in p]


def test_base_rev_fixture_is_one_revision_line():
    lines = (FIXTURES / "base_rev").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and lines[0].startswith("^") and len(lines[0]) == 41


# --- part 3: the reconstruction of a handed order, and who confirmed it -------------------------

RECONSTRUCTION = base.Contour.RECONSTRUCTION
RECONSTRUCTION_VERB = sub_plan.RECONSTRUCTION_WRITER
CONFIRMATION_VERB = sub_plan.CONFIRMATION_WRITER


def _confirmed_digest(text: str = RECONSTRUCTION) -> str:
    return sub_plan.reconstruction_digest(text)


def _child_submits(contour, **flags) -> dict:
    """`submit-plan` of the plan the contour last wrote, run as the child, on the state it has."""
    with contour.as_child():
        return contour.child.run("submit_plan", session=CHILD, plan=contour.plan, **flags)


def _child_states(contour, text: str) -> dict:
    with contour.as_child():
        return contour.child.run("plan", session=CHILD, reconstruction=text)


def _refusals(contour) -> list[str]:
    """What the method refusal says of the plan the contour last wrote, as the child's state holds it."""
    doc = plan_mod.load_plan(contour.plan)
    return cli_plan._method_before_reconstruction_blockers(contour.child_state(), doc, contour.store)


def test_mutant_reconstruction_unrecorded_registered(monkeypatch):
    assert "reconstruction_unrecorded" in MUTANTS
    MUTANTS["reconstruction_unrecorded"](monkeypatch)
    assert cli_plan._method_before_reconstruction_blockers(None, None, None) == [], \
        "the planted mutant accepts a method with no reconstruction recorded"


def test_confirmer_recorded_with_parent_confirmation(contour):
    assert contour.submit(reviewed=False)["ok"] is True
    confirmation = {"confirmer": PARENT, "reconstruction_sha256": _confirmed_digest()}
    assert contour.entry()["reconstruction_confirmation"] == confirmation
    record = sub_plan.read(contour.store.load(PARENT), 1, contour.store)
    assert record.reconstruction == RECONSTRUCTION and record.parent_confirmation == confirmation
    assert sub_plan.reconstruction_confirmed(record)

    # a missing confirmer: the confirmation is not one, and the writer records none
    anonymous = sub_plan.SubPlanRecord.from_dict(
        {**record.to_dict(), "parent_confirmation": {**confirmation, "confirmer": ""}})
    assert not sub_plan.reconstruction_confirmed(anonymous)
    parent = contour.store.load(PARENT)
    with pytest.raises(sub_plan.SubPlanError, match="who confirmed"):
        sub_plan.write_reconstruction_confirmation(parent, 1, "  ", RECONSTRUCTION)


def test_a_confirmation_without_its_confirmer_does_not_admit_the_method(contour):
    """The confirmation the parent side holds lost its confirmer (hand-edited state): the method
    is refused as unconfirmed, and the same submission is accepted once the parent confirms."""
    assert contour.submit(reviewed=False, reconstructed=False)["ok"] is False
    assert _child_states(contour, RECONSTRUCTION)["ok"] is True
    assert contour.confirm_reconstruction()["ok"] is True
    parent = contour.store.load(PARENT)
    parent.stage_approvals[sub_plan.approval_key(parent, 1)]["reconstruction_confirmation"][
        "confirmer"] = ""
    contour.store.save(parent)
    refused = _child_submits(contour)
    assert refused["ok"] is False and CONFIRMATION_VERB in base._text_of(refused)
    assert contour.confirm_reconstruction()["ok"] is True
    assert _child_submits(contour)["ok"] is True


def test_subplan_record_loads_without_new_fields():
    old = {"stage": 1, "means": "Edit", "method": "split the module", "procedure": "1. read 2. edit",
           "conditions": "- c"}
    record = sub_plan.SubPlanRecord.from_dict(old)
    assert record.reconstruction == "" and record.parent_confirmation == {} and not record.malformed
    assert not sub_plan.reconstruction_confirmed(record)

    carrying = sub_plan.SubPlanRecord.from_dict({
        **old, "reconstruction": RECONSTRUCTION,
        "parent_confirmation": {"confirmer": "p", "reconstruction_sha256": _confirmed_digest()}})
    assert sub_plan.reconstruction_confirmed(carrying)
    assert sub_plan.approval_digest(carrying) == sub_plan.approval_digest(record), \
        "the two fields are the engine's and bind no approval of the method"
    assert {"reconstruction", "parent_confirmation"} <= set(sub_plan.DIGEST_EXCLUDED)

    assert "parent_confirmation" in sub_plan.SubPlanRecord.from_dict(
        {**old, "parent_confirmation": "yes"}).malformed

    state = SessionState(session_id="s", task_id="t")
    state.sub_plan_records[sub_plan.record_key(1, 0)] = dict(old)
    read = sub_plan.read(state, 1)
    assert read is not None and read.method == "split the module" and read.reconstruction == ""


def test_method_refused_before_reconstruction_and_confirmation(contour):
    refused = contour.submit(reviewed=False, reconstructed=False)
    text = base._text_of(refused)
    assert refused["ok"] is False and "above the size line" in text
    assert RECONSTRUCTION_VERB in text, "the refusal names the way on"
    assert not contour.child_state().plan_verified

    # the way on, walked: the child states it, the parent confirms it, the method is accepted
    assert _child_states(contour, RECONSTRUCTION)["ok"] is True
    unconfirmed = _child_submits(contour)
    assert unconfirmed["ok"] is False
    assert CONFIRMATION_VERB in base._text_of(unconfirmed), "now it names the parent's verb"
    assert RECONSTRUCTION_VERB not in base._text_of(unconfirmed)

    assert contour.confirm_reconstruction()["ok"] is True
    assert _child_submits(contour)["ok"] is True
    assert _refusals(contour) == []

    # restating it after the confirmation unconfirms it: the confirmation is bound to the text
    assert _child_states(contour, RECONSTRUCTION + " and the suite stays green")["ok"] is True
    [again] = _refusals(contour)
    assert "changed after it confirmed" in again and CONFIRMATION_VERB in again


def test_reconstruction_written_by_one_verb_only(contour):
    assert sub_plan.ENGINE_FIELD_WRITERS["reconstruction"] == RECONSTRUCTION_VERB
    assert sub_plan.ENGINE_FIELD_WRITERS["parent_confirmation"] == CONFIRMATION_VERB
    assert {"reconstruction", "parent_confirmation"} <= set(sub_plan.REPLAN_ENGINE_FIELDS)

    # a plan file stating either is refused, naming the verb that writes it
    stated = contour.submit(contour.text(reconstruction="the order asks for something else"),
                            reviewed=False)
    assert stated["ok"] is False and RECONSTRUCTION_VERB in base._text_of(stated)
    text = contour.text()
    forged = text.replace(
        "[meta.sub_plan]",
        '[meta.sub_plan]\nparent_confirmation = {confirmer = "me", reconstruction_sha256 = "x"}', 1)
    assert forged != text
    before = contour.entry()
    carried = contour.submit(forged, reviewed=False)
    assert carried["ok"] is False and CONFIRMATION_VERB in base._text_of(carried)
    assert contour.entry() == before, "the parent side's confirmation is what the verb wrote"

    # a replan file adding or changing either is refused the same way, and never stored
    state = SessionState(session_id="s", task_id="t")
    stored = base._rec()
    state.sub_plan_records["1"] = {**stored.to_dict(), "reconstruction": RECONSTRUCTION}
    for field, value, verb in (
            ("reconstruction", "another understanding", RECONSTRUCTION_VERB),
            ("parent_confirmation", {"confirmer": "me", "reconstruction_sha256": "x"},
             CONFIRMATION_VERB)):
        changed = sub_plan.SubPlanRecord.from_dict({**stored.to_dict(), field: value})
        problems = sub_plan.replan_record_blockers(
            state, SimpleNamespace(meta=SimpleNamespace(sub_plan=changed)))
        assert any(verb in p and field in p for p in problems), (field, problems)
    kept = sub_plan.SubPlanRecord.from_dict(
        {**stored.to_dict(), "reconstruction": "another understanding"})
    sub_plan.carry_engine_fields(state, SimpleNamespace(meta=SimpleNamespace(sub_plan=kept)))
    assert kept.reconstruction == RECONSTRUCTION

    # the writers: each field is written from one verb's module
    source = Path(sub_plan.__file__).parent

    def callers(name):
        return sorted(p.name for p in source.glob("*.py") if p.name != "sub_plan.py"
                      and re.search(rf"\b{name}\(", p.read_text(encoding="utf-8")))
    assert callers("write_reconstruction") == ["cli_plan.py"]
    assert callers("write_reconstruction_confirmation") == ["cli_approval.py"]

    # the child cannot confirm its own reconstruction: the verb is the session that ordered the stage's
    _code, body, _err = contour.own("approve-stage-resources", "--confirm-reconstruction", "--stage", "1")
    assert body.get("ok") is not True
    assert contour.entry() == before, "the child's call wrote nothing on the parent side"

    # the same call made directly, naming the parent's session with the child's own session in the
    # environment (the route `agentctl-own.py` closes by fixing `--session`): refused by the caller
    # check of the verb, for the read and for the confirmation, and nothing is written
    digest = _confirmed_digest(sub_plan.stored_reconstruction(contour.child_state(), 1))
    contour.mp.setenv(own_contour.OWN_SESSION_ENV, CHILD)
    try:
        for flags in ({}, {"reconstruction_sha256": digest}):
            direct = contour.parent_runs(confirm_reconstruction=True, **flags)
            assert direct["ok"] is False and "never the session that handed it a stage" in \
                direct["detail"], direct
            assert direct.get("data", {}).get("reconstruction") is None
    finally:
        contour.mp.delenv(own_contour.OWN_SESSION_ENV)
    assert contour.entry() == before, "the direct call wrote nothing on the parent side"


def test_parent_confirms_the_text_it_read_and_no_other(contour):
    assert contour.submit(reviewed=False, reconstructed=False)["ok"] is False
    first = "the order asks for the module split"
    assert _child_states(contour, first)["ok"] is True

    # the read form: text and digest are returned, nothing is confirmed
    read = contour.read_reconstruction()
    assert read["ok"] is False
    assert read["data"] == {"child": CHILD, "stage": 1, "reconstruction": first,
                            "reconstruction_sha256": _confirmed_digest(first)}
    assert first in read["detail"] and _confirmed_digest(first) in read["detail"]
    assert CONFIRMATION_VERB in read["detail"]
    assert "reconstruction_confirmation" not in contour.entry()

    # the child restates after the parent read; confirming the digest it read is refused
    second = first + ", behind the same imports"
    assert _child_states(contour, second)["ok"] is True
    stale = contour.confirm_reconstruction(_confirmed_digest(first))
    assert stale["ok"] is False and second in stale["detail"] and _confirmed_digest(second) in \
        stale["detail"] and "--reconstruction-sha256" in stale["detail"], stale
    assert stale["data"]["reconstruction"] == second
    assert "reconstruction_confirmation" not in contour.entry()
    assert _child_submits(contour)["ok"] is False

    # the way on named by the refusal: read the current text, confirm its digest
    current = contour.read_reconstruction()["data"]["reconstruction_sha256"]
    assert current == _confirmed_digest(second)
    admitted = contour.confirm_reconstruction(current.upper())
    assert admitted["ok"] is True and current in admitted["detail"], admitted
    assert contour.entry()["reconstruction_confirmation"] == {
        "confirmer": PARENT, "reconstruction_sha256": current}
    assert _child_submits(contour)["ok"] is True


def test_the_two_readers_of_a_confirmation_agree_after_a_restatement(contour):
    """`sub_plan.read` + `reconstruction_confirmed` (the record reader: it fills a sub-plan record's
    confirmation from the parent's state, and the handoff block is built from it) and the live check
    of the method refusal (the child's submission side) answer alike at each point of the sequence.
    No dispatch gate refuses on the confirmation: its readers are the child's own method check and
    the handoff block (`sub_plan.approved_for_handoff`), which is left out when it is missing."""
    assert contour.submit(reviewed=False)["ok"] is True

    def readers() -> tuple[bool, bool]:
        record = sub_plan.read(contour.store.load(PARENT), 1, contour.store)
        return sub_plan.reconstruction_confirmed(record), not _refusals(contour)

    assert readers() == (True, True)
    assert _child_states(contour, RECONSTRUCTION + " and the suite stays green")["ok"] is True
    assert readers() == (False, False), "a restatement unconfirms it for both readers"
    assert contour.confirm_reconstruction()["ok"] is True
    assert readers() == (True, True)


def test_the_reply_to_a_stated_reconstruction_names_the_verb_that_carries_the_method(contour):
    """`plan --reconstruction` is run before `submit-plan` and also by a child that already
    executes, whose method moves through `replan --plan`: the reply names both, not `submit-plan`
    alone."""
    assert contour.submit(reviewed=False)["ok"] is True
    detail = _child_states(contour, RECONSTRUCTION + " and the suite stays green")["detail"]
    assert "`submit-plan`" in detail and "`replan --plan`" in detail, detail


def _own_replan(contour, method: str):
    """`replan --plan` of a plan stating `method`, through the channel a linked child has: (exit
    code, JSON body, stderr)."""
    return contour.own("replan", "--plan", contour.write(contour.text(method)))


def _stored_method(contour) -> str:
    return sub_plan.read(contour.store.load(PARENT), 1, contour.store).method


def test_replan_after_restatement_refreshes_engine_fields_not_refused(contour, monkeypatch):
    """A replan carries the stored engine fields into the new record; the live ones may have moved
    on since (a restatement after the confirmation), and that is not a plan file stating them.
    What a replan that moves the method meets after a restatement is the confirmation of the
    restated text: refused before it, stored after it. (The user's authorization of a plan edit
    is a gate of its own, switched off here as in the other replan tests.)"""
    monkeypatch.setenv("AGENTCTL_REPLAN_AUTHORIZATION", "0")
    assert contour.submit(reviewed=False)["ok"] is True
    restated = RECONSTRUCTION + " and the suite stays green"
    assert _child_states(contour, restated)["ok"] is True
    child = contour.child_state()

    def replan_doc():
        doc = plan_mod.load_plan(contour.plan)
        sub_plan.carry_engine_fields(child, doc)
        return doc

    with pytest.raises(sub_plan.SubPlanError, match="engine did not write"):
        sub_plan.record_carried_by(child, replan_doc(), contour.store)

    original = _stored_method(contour)
    moved = "split it differently"
    code, body, err = _own_replan(contour, moved)
    said = json.dumps(body) + err
    assert "not the executor's to apply" in said and "replan after" in said, (code, body, err)
    assert CONFIRMATION_VERB in said and "--reconstruction-sha256" in said
    assert _stored_method(contour) == original, "the method nobody confirmed was not stored"
    assert sub_plan.stored_reconstruction(contour.child_state(), 1) == restated

    # the way on, walked: the parent reads the restated text, confirms its digest, the replan is taken
    read = contour.read_reconstruction()
    assert read["ok"] is False and read["data"]["reconstruction"] == restated
    assert contour.confirm_reconstruction()["ok"] is True
    code, body, err = _own_replan(contour, moved)
    assert code == 0 and body.get("ok") is True, (code, body, err)
    assert _stored_method(contour) == moved
    refreshed = sub_plan.read(contour.store.load(PARENT), 1, contour.store)
    assert refreshed.reconstruction == restated and sub_plan.reconstruction_confirmed(refreshed)


def test_replan_with_a_confirmed_reconstruction_still_works(contour, monkeypatch):
    """Nothing was restated: the replan that moves the method meets no new refusal; and a replan
    leaving the method as it is is no concern of the reconstruction even after a restatement."""
    monkeypatch.setenv("AGENTCTL_REPLAN_AUTHORIZATION", "0")
    assert contour.submit(reviewed=False)["ok"] is True
    moved = "split it differently"
    code, body, err = _own_replan(contour, moved)
    assert code == 0 and body.get("ok") is True, (code, body, err)
    assert _stored_method(contour) == moved

    assert _child_states(contour, RECONSTRUCTION + " and the suite stays green")["ok"] is True
    code, body, err = _own_replan(contour, moved)
    assert code == 0 and body.get("ok") is True, (code, body, err)


def test_frame_carrier_exempt_from_method_refusal(home_store, venued_fixtures_dir, tmp_path):
    assert base._frame_submission(home_store, venued_fixtures_dir, tmp_path).ok
    state = home_store.load(PARENT)
    assert state.plan_stack and "0:1" in state.sub_plan_records
    assert sub_plan.reconstruction_key(1) not in state.sub_plan_records
    doc = plan_mod.load_plan(state.plan_path)
    assert doc.meta.sub_plan is not None and doc.meta.sub_plan.method
    assert cli_plan._method_before_reconstruction_blockers(state, doc, home_store) == []

    # it is the pushed frame that exempts it: the same plan from a linked session is refused
    linked = SessionState(session_id="kid", task_id="t",
                          parent_link={"parent_session": PARENT, "stage_index": 1})
    refused = cli_plan._method_before_reconstruction_blockers(linked, doc, home_store)
    assert refused and RECONSTRUCTION_VERB in refused[0]
    framed = SessionState(session_id="kid", task_id="t", plan_stack=list(state.plan_stack),
                          parent_link={"parent_session": PARENT, "stage_index": 1})
    assert cli_plan._method_before_reconstruction_blockers(framed, doc, home_store) == []


def test_other_flows_exempt_from_method_refusal(contour, venued_fixtures_dir):
    doc = plan_mod.load_plan(str(venued_fixtures_dir / "plan_two_stage.toml"))
    assert doc.meta.sub_plan is None
    linked = SessionState(session_id="kid", task_id="t",
                          parent_link={"parent_session": PARENT, "stage_index": 1})
    assert cli_plan._method_before_reconstruction_blockers(linked, doc, contour.store) == []
    base._described(contour.store, PARENT, lazy=False, minutes=3, in_thread=False)
    assert contour.submit(reviewed=False, reconstructed=False)["ok"] is True, \
        "a stage below the line is asked for no reconstruction"
    assert sub_plan.reconstruction_key(1) not in contour.child_state().sub_plan_records


def _sized_plan(tmp_path: Path, name: str, size: str) -> "plan_mod.PlanDoc":
    from test_order_agreement import _plan
    path = Path(_plan(tmp_path, name=name))
    text = path.read_text(encoding="utf-8")
    anchor = 'place = "the seam the agreement gate holds"\n'
    assert anchor in text
    path.write_text(text.replace(anchor, anchor + size + "\n", 1), encoding="utf-8")
    return plan_mod.load_plan(str(path))


def test_replan_lowering_declared_size_is_description_change(tmp_path):
    assert {"declared_size", "size_flags", "expected_minutes"} <= set(gates.STAGE_DESCRIPTION_LEAVES)
    assert not {"declared_size", "size_flags", "expected_minutes"} & set(gates.STAGE_METHOD_LEAVES)

    large = _sized_plan(tmp_path, "large.toml", "declared_size = 400")
    small = _sized_plan(tmp_path, "small.toml", "declared_size = 10")
    assert plan_mod.is_two_sided(large.meta.order)

    lowered = gates.classify_replan(large, small)
    assert lowered.description == ("stage 1 declared_size",)
    assert lowered.product == () and lowered.method == ()
    assert lowered.restamps is False, "a size change is the user's: nothing is carried over it"
    assert gates.classify_replan(small, large).description == ("stage 1 declared_size",)

    flagged = _sized_plan(tmp_path, "flagged.toml", "declared_size = 400\nsize_flags = [\"external\"]")
    timed = _sized_plan(tmp_path, "timed.toml", "declared_size = 400\nexpected_minutes = 3")
    assert gates.classify_replan(large, flagged).description == ("stage 1 size_flags",)
    assert gates.classify_replan(large, timed).description == ("stage 1 expected_minutes",)
    assert gates.classify_replan(large, large) == gates.ReplanClasses()


_GATES = ("brief refusal", "presentation blocker", "resource-approval start refusal",
          "estimate start refusal", "stage-resources approval", "resource approval",
          "approval writer", "lazy-below-line check", "method refusal", "estimate-correct")


def _gates_engaged(store, tmp_path, fixtures_dir, minutes) -> dict:
    """For stage 1 of the parent session declared `minutes` long (None: undeclared), whether each
    gate that draws the size line treats it as above the line. Each is driven through its own
    entry point."""
    base._described(store, PARENT, lazy=True, minutes=minutes, in_thread=False)
    state = store.load(PARENT)
    stage = state.stage(1)
    plan_path = base._new_form_plan(fixtures_dir, tmp_path, minutes=minutes)
    lazy_doc = plan_mod.load_plan(base._new_form_plan(fixtures_dir, tmp_path, lazy=(1,), minutes=minutes))
    bare = store.load(PARENT)
    bare.stages = []
    linked = SessionState(session_id="kid", task_id="t",
                          parent_link={"parent_session": PARENT, "stage_index": 1})
    asked = SimpleNamespace(meta=SimpleNamespace(sub_plan=base._rec()))
    writes = store.load(PARENT)
    writes.stage(1).lazy = False
    cli_approval._write_stage_approvals(writes, store, by_agent=False)
    below = "below the size line"
    corrected = store.load(PARENT)
    corrected.session_id = "estimate-probe"
    sub_plan.agree_copy(corrected, 1, **sub_plan.figure_of(10, None), basis="agreed first figure",
                        author=PARENT, agreer=PARENT, authority="agent", user_approved=None)
    store.save(corrected)
    return {
        "estimate-correct": "has no sub-plan record with an estimate" in cli_approval.cmd_estimate_correct(
            Namespace(session="estimate-probe", stage=1, minutes=12.0, usd=None, basis="the figure moved",
                      by="agent"), store=store).detail,
        "brief refusal": brief_order.resolve_size(
            stage=stage, declared_size=None, size_flags=(), thr=Thresholds()).above,
        "presentation blocker": bool(gates.unplanned_stage_blockers(bare, plan_path, store=store)),
        "resource-approval start refusal": bool(gates.parent_resource_dispatch_blockers(state, stage, None)),
        "estimate start refusal": bool(gates.estimate_dispatch_blockers(state, stage, None)),
        "stage-resources approval": below not in cli_approval.cmd_approve_stage_resources(
            Namespace(session=PARENT, stage=1, confirm_reconstruction=False), store=store).detail,
        "resource approval": below not in cli_approval.cmd_approve_resources(
            Namespace(session=PARENT, stage=1, by="fedor"), store=store).detail,
        "approval writer": "parent_resource_approval" in sub_plan.approval_entry(writes, 1),
        "lazy-below-line check": not submission._lazy_below_threshold_violations(lazy_doc),
        "method refusal": bool(cli_plan._method_before_reconstruction_blockers(linked, asked, store)),
    }


def _sizing_stub(monkeypatch, above: bool):
    def stub(stage, thr):
        return above
    for module in (plan_mod, cli_approval, cli_plan, gates):
        monkeypatch.setattr(module, "stage_above_threshold", stub)


def test_size_gates_share_one_predicate(home_store, venued_fixtures_dir, tmp_path, monkeypatch):
    base._executing(home_store, venued_fixtures_dir, PARENT)
    drive = lambda minutes: _gates_engaged(home_store, tmp_path, venued_fixtures_dir, minutes)  # noqa: E731

    # the predicate itself decides: undeclared is above, a short declared stage is below, and
    # every gate agrees with it
    assert drive(None) == dict.fromkeys(_GATES, True)
    assert drive(3) == dict.fromkeys(_GATES, False)

    # and it is the one predicate they read: forcing it moves every gate, in both directions
    _sizing_stub(monkeypatch, above=False)
    assert drive(None) == dict.fromkeys(_GATES, False)
    _sizing_stub(monkeypatch, above=True)
    assert drive(3) == dict.fromkeys(_GATES, True)

    # the readers that are not driven above are bound by name, so a second predicate cannot hide:
    # no module computes the line from the thresholds itself
    agentctl_dir = Path(sub_plan.__file__).parent
    spawn_source = (agentctl_dir.parent / "spawn-specialist.py").read_text(encoding="utf-8")
    assert "classify.recorded_above(" in spawn_source and "above_threshold(" not in spawn_source
    weight = classify.WeightClass
    assert classify.recorded_above(weight.SUBSTANTIVE.value)
    assert not classify.recorded_above(weight.SMALL_CHANGE.value)
    assert not classify.recorded_above(weight.CHAT.value) and not classify.recorded_above(None)
    for path in sorted(agentctl_dir.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        if path.name not in ("classify.py", "config.py", "cli_common.py"):
            assert not re.search(r"small_change_max_lines|substantive_wall_clock_min", source), path.name
        calls = re.findall(r"(?<![\w.])(?:classify\.)?above_threshold\(", source)
        assert not calls or path.name in ("classify.py", "plan.py", "brief_order.py"), path.name


def _small_task_sequence(store) -> list:
    """The directives a small change walks, start to the resolution gate: command, ok, node,
    action, marker, and for `drive` the commands it ran."""
    from agentctl import cli
    from test_drive_close import _close_ns, _drive_ns, _start

    sid, steps = "small-task", []

    def note(command, directive):
        trace = [c["command"] for c in (directive.data or {}).get("trace", [])]
        steps.append([command, directive.ok, directive.node, directive.action, directive.marker, trace])

    note("start", _start(store, sid))
    note("drive", cli.cmd_drive(_drive_ns(sid, changed_lines=3, files=1), store=store))
    note("close", cli.cmd_close(_close_ns(sid, status="passed"), store=store))
    note("close-gate", cli.cmd_close(_close_ns(sid), store=store))
    return steps


def test_small_task_directive_sequence_unchanged(store):
    """A small change meets none of the order, reconstruction or size gates: the directives it is
    given are those the engine gave it at the revision the order-plan separation began from
    (`fixtures/brief_order_part/base_rev`); `small_task_sequence.json` is what that revision's
    engine returned for `_small_task_sequence`, captured from a `git archive` of it."""
    golden = json.loads((FIXTURES / "small_task_sequence.json").read_text(encoding="utf-8"))
    assert _small_task_sequence(store) == golden
