"""`method_statement.judge_text`: the whole-text judge, read all at once rather than statement by
statement.

Difficulty removed: a per-statement judge stopped a customer-side order, a brief or a stage description
on a single method/how-built remark even when the text, taken as a whole, still named its result — the
two misnamed `..._reported`/`..._is_defect` tests in `test_method_statement_rule.py` were the direct
evidence (see `method_statement.py`'s stage-1 principle). `judge_text` fixes the unit of judgment at its
source: its verdict stops only a text that never names its result at all, or one it could not read, and
carries every method/how-built remark found inside a text that does name its result as a report beside
the verdict. On an order's customer side, a brief and a stage description a second, separate answer is
asked about the fields that state the requirement (`side_of`): it stops only where the judge says they
are not free and code finds a quote in one of them.

Every test here stubs the judge's runner; no paid model call is made.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentctl import grounding_judge as GJ
from agentctl import method_statement as M
from agentctl import render
from agentctl.plan import load_plan
from lib import runtime_models
from test_order_phase import home, ostore  # noqa: F401  (fixtures)

SCRIPTS = Path(__file__).resolve().parents[1]

CUSTOMER_TEXT = "the release ships a tagged artifact that the customer can install"
HOW_BUILT_QUOTE = "the release command is a shell script"
NO_RESULT_TEXT = "tags releases automatically from a cron job on the build host"
BINDING_TEXT = "no change to the release branch"


class WholeJudge:
    """A stand-in for the host-model runner behind `judge_text`: records every (place, text) it is
    shown and always answers with `verdict` and `remarks`, or fails when `fail`. Where the prompt asks
    a second answer, it is `side` as `(free, quotes)`; `side=None` leaves it out of the reply."""

    def __init__(self, verdict=M.RESULT_NAMED, *, remarks=None, fail=False, stdout=None, side=(True, ())):
        self.verdict = verdict
        self.remarks = remarks if remarks is not None else []
        self.fail = fail
        self.stdout = stdout
        self.side = side
        self.calls: list[tuple[str, str]] = []
        self.prompts: list[str] = []

    def __call__(self, argv, timeout=None, stdin=None):
        self.prompts.append(stdin)
        place = re.search(r"stands in the place `(\w+)`", stdin).group(1)
        text = stdin.split("Text:\n", 1)[1].rstrip("\n")
        self.calls.append((place, text))
        if self.fail:
            return SimpleNamespace(returncode=1, stdout="", stderr="unavailable", timed_out=False)
        if self.stdout is not None:
            return SimpleNamespace(returncode=0, stdout=self.stdout, stderr="", timed_out=False)
        reply = {"verdict": self.verdict, "reason": "stub", "remarks": self.remarks}
        if SIDE_ASKED in stdin and self.side is not None:
            reply["customer_side"] = {"free": self.side[0], "quotes": list(self.side[1])}
        return SimpleNamespace(returncode=0, stdout=json.dumps(reply), stderr="", timed_out=False)


SIDE_ASKED = '"customer_side": {"free"'


def test_judge_text_prompt_holds_text_conditions_and_rule():
    judge = WholeJudge()

    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, conditions=BINDING_TEXT, runner=judge)

    [(place, text)] = judge.calls
    prompt = judge.prompts[0]
    assert place == M.CUSTOMER_SIDE
    assert text == CUSTOMER_TEXT
    assert BINDING_TEXT in prompt
    assert prompt.index(BINDING_TEXT) < prompt.index("Text:\n")
    assert M.WHOLE_RULE_TEXT in prompt
    assert M.RULE_TEXT not in prompt, "the whole-text judge reads its own rule, not the statement rule"


def _order(**side):
    """A new-form order with one binding condition, its customer side being `side` over a default."""
    from agentctl import plan as plan_mod

    fields = {"step": "cutting a release", "missing": "a command that tags it",
              "product": "the release command", "criterion_type": "measurable",
              "checks": [{"id": "A1", "kind": "direct", "text": "the command tags a release"},
                         {"id": "A2", "kind": "mediated", "text": "the tag shows in the release list",
                          "reason": "the list is what the customer reads"}]}
    return plan_mod._parse_order({
        "customer_id": "c1", "customer": "a customer", "customer_side": {**fields, **side},
        "binding_conditions": [{"id": "B1", "text": BINDING_TEXT, "set_by": "user",
                                "objection": {"text": "an objection to it", "by": "agent"}}]})


def test_binding_conditions_never_in_judged_text(monkeypatch, tmp_path):
    """The binding conditions are handed to the judge beside the text and are never part of it: in
    the three text functions, and in what the engine sends at a stage description."""
    from test_stage_order_subplan import _described_doc

    order = _order()
    assert BINDING_TEXT not in M.order_whole_text(order)
    assert BINDING_TEXT in M.order_conditions_text(order)
    assert "an objection to it" in M.order_conditions_text(order)

    condition = {"id": "BCZETA9", "text": "the build host runs Linux", "set_by": "user"}
    doc = _described_doc(binding_conditions=[condition])
    assert condition["text"] not in M.description_whole_text(doc, 1)
    assert condition["text"] not in M.brief_whole_text(doc, 1)
    assert M.stage_conditions_text(doc, 1) == condition["text"]

    monkeypatch.setattr(M, "cache_dir", lambda: tmp_path / "cache")
    judge = WholeJudge()
    render.stage_description_site_findings(doc, 1, runner=judge)
    assert len(judge.calls) == 2, "the verdict and the second answer are asked apart"
    for (_, text), prompt in zip(judge.calls, judge.prompts):
        assert condition["text"] not in text
        assert condition["text"] in prompt, "the judge is given the conditions beside the text"


def test_customer_side_text_holds_acceptance_checks():
    """How the product is accepted is part of whether the result can be checked: the text the judge
    reads for the customer side holds the criterion type and each check's kind, text and reason."""
    text = M.order_whole_text(_order(criterion_type="acceptance-review"))

    assert "customer side criterion type: acceptance-review" in text
    for part in ("acceptance check A1", "kind: direct", "text: the command tags a release",
                 "acceptance check A2", "kind: mediated", "text: the tag shows in the release list",
                 "reason: the list is what the customer reads"):
        assert part in text, part
    for part in ("cutting a release", "a command that tags it", "the release command"):
        assert part in text, part


def test_judge_text_site_is_context_not_judged():
    judge = WholeJudge()

    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, site="a sibling statement nearby", runner=judge)

    prompt = judge.prompts[0]
    assert "a sibling statement nearby" in prompt
    [(_, text)] = judge.calls
    assert "a sibling statement nearby" not in text


def test_judge_text_reports_remark_without_stopping():
    judge = WholeJudge(M.RESULT_NAMED, remarks=[
        {"quote": HOW_BUILT_QUOTE, "verdict": M.HOW_BUILT, "reason": "stub"}])
    text = f"stage 1 ships a tagged release; {HOW_BUILT_QUOTE}"

    reply = M.judge_text(text, M.BRIEF, runner=judge)

    assert reply["verdict"] == M.RESULT_NAMED
    assert reply["remarks"] == [{"quote": HOW_BUILT_QUOTE, "verdict": M.HOW_BUILT, "reason": "stub"}]


def test_judge_text_stop_only_without_result():
    """A text that names its result is not stopped whatever places the judge reports in it; a text
    whose result is not named is stopped."""
    text = f"stage 1 ships a tagged release; {HOW_BUILT_QUOTE}"
    named = WholeJudge(M.RESULT_NAMED, remarks=[
        {"quote": HOW_BUILT_QUOTE, "verdict": M.HOW_BUILT, "reason": "stub"},
        {"quote": "ships a tagged release", "verdict": M.METHOD, "reason": "stub"}])

    found, remarks = M.whole_site_findings("the brief", M.BRIEF, text, runner=named)

    assert found == []
    assert [(r.verdict, r.quote) for r in remarks] == [(M.HOW_BUILT, HOW_BUILT_QUOTE),
                                                       (M.METHOD, "ships a tagged release")]

    [finding], remarks = M.whole_site_findings("the brief", M.BRIEF, NO_RESULT_TEXT, runner=WholeJudge(M.NO_RESULT))

    assert finding.verdict == M.NO_RESULT and remarks == []
    assert M.is_defect(finding.verdict, finding.place)
    assert M.judge_text(NO_RESULT_TEXT, M.CUSTOMER_SIDE, runner=WholeJudge(M.NO_RESULT))["verdict"] == M.NO_RESULT


def test_judge_text_unread_stops_and_is_not_cached(tmp_path):
    judge = WholeJudge(fail=True)

    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=judge, cache=tmp_path)

    assert reply["verdict"] == M.COULD_NOT_READ
    assert not list(tmp_path.glob("*.json"))


def test_judge_text_drops_quote_not_in_text():
    """A quote the text does not hold is dropped and counted; one that differs from the text only in
    whitespace is kept."""
    text = "stage 1 ships a tagged release;\n  the release   command is a shell script"
    judge = WholeJudge(M.RESULT_NAMED, remarks=[
        {"quote": "a quote never written in the text", "verdict": M.HOW_BUILT, "reason": "stub"},
        {"quote": HOW_BUILT_QUOTE, "verdict": M.HOW_BUILT, "reason": "stub"}])

    reply = M.judge_text(text, M.CUSTOMER_SIDE, runner=judge)

    assert [r["quote"] for r in reply["remarks"]] == [HOW_BUILT_QUOTE]
    assert reply["unverified"] == 1


def test_judge_text_keeps_quote_present_in_text():
    text = f"stage 1 ships a tagged release; {HOW_BUILT_QUOTE}"
    judge = WholeJudge(M.RESULT_NAMED, remarks=[
        {"quote": HOW_BUILT_QUOTE, "verdict": M.HOW_BUILT, "reason": "stub"},
        {"quote": "a quote never written in the text", "verdict": M.METHOD, "reason": "stub"}])

    reply = M.judge_text(text, M.BRIEF, runner=judge)

    assert [r["quote"] for r in reply["remarks"]] == [HOW_BUILT_QUOTE]


def test_judge_text_caches_by_digest_of_inputs(tmp_path):
    first = WholeJudge(M.RESULT_NAMED)
    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=first, cache=tmp_path)

    second = WholeJudge(fail=True)  # would raise JudgeUnavailable if actually asked
    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=second, cache=tmp_path)

    assert reply["verdict"] == M.RESULT_NAMED
    assert second.calls == []


def test_judge_text_cache_key_holds_conditions_and_model(monkeypatch, tmp_path):
    first = WholeJudge(M.RESULT_NAMED)
    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, conditions="a binding condition", runner=first,
                 cache=tmp_path)

    other_conditions = WholeJudge(M.NO_RESULT)
    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, conditions="a different binding condition",
                         runner=other_conditions, cache=tmp_path)
    assert other_conditions.calls  # the differing conditions forced a fresh call, not a cache hit
    assert reply["verdict"] == M.NO_RESULT

    same = WholeJudge(fail=True)
    assert M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, conditions="a binding condition", runner=same,
                        cache=tmp_path)["verdict"] == M.RESULT_NAMED
    assert same.calls == []

    monkeypatch.setattr(GJ, "_WHOLE_JUDGE_MODEL", "another-model")
    other_model = WholeJudge(M.NO_RESULT)
    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, conditions="a binding condition",
                         runner=other_model, cache=tmp_path)
    assert other_model.calls  # a verdict read by one model is not served for another
    assert reply["verdict"] == M.NO_RESULT


def test_judge_text_malformed_reply_is_could_not_read():
    judge = WholeJudge(stdout="not json at all")

    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=judge)

    assert reply["verdict"] == M.COULD_NOT_READ


def test_judge_text_unknown_remark_verdict_is_could_not_read():
    judge = WholeJudge(stdout=json.dumps(
        {"verdict": M.RESULT_NAMED, "reason": "stub",
         "remarks": [{"quote": HOW_BUILT_QUOTE, "verdict": "bogus", "reason": "stub"}]}))

    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=judge)

    assert reply["verdict"] == M.COULD_NOT_READ


def test_judge_text_uses_strongest_tier_of_model_table(monkeypatch):
    seen = {}

    def fake_build_launch_argv(host, model, *, workspace=None, lean=False, structured_output=False):
        seen["model"] = model
        return ["echo"]

    monkeypatch.setattr(GJ.host_llm, "build_launch_argv", fake_build_launch_argv)
    judge = WholeJudge(M.RESULT_NAMED)

    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=judge)

    table = runtime_models.COMPLEXITY_MODEL_BY_HOST[runtime_models.HOST_CLAUDE]
    strongest = list(table)[-1]
    assert strongest == "high", "the model table lists its tiers from the weakest to the strongest"
    assert seen["model"] == table[strongest]
    assert seen["model"] != GJ._JUDGE_MODEL


def test_statement_judge_keeps_its_model_tier(monkeypatch):
    """`judge` (the per-statement judge) is untouched by the new optional `model` parameter on `_ask`:
    with none passed it still launches the statement judge's own tier."""
    seen = {}

    def fake_build_launch_argv(host, model, *, workspace=None, lean=False, structured_output=False):
        seen["model"] = model
        return ["echo"]

    monkeypatch.setattr(GJ.host_llm, "build_launch_argv", fake_build_launch_argv)

    def runner(argv, timeout=None, stdin=None):
        return SimpleNamespace(returncode=0, stdout=json.dumps({"verdict": M.NEITHER, "reason": "stub"}),
                                stderr="", timed_out=False)

    M.judge(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=runner)

    assert seen["model"] == GJ._JUDGE_MODEL


# --- the engine sites --------------------------------------------------------------------------------


def _fresh_cache(monkeypatch, tmp_path, name):
    """Point the engine sites' judge cache at an empty directory, so a red and a green case over one
    text each ask their own judge."""
    monkeypatch.setattr(M, "cache_dir", lambda: tmp_path / name)


def test_customer_side_stops_without_result_and_reports_places(ostore, tmp_path, monkeypatch):  # noqa: F811
    """The order review's `pass`: refused when the customer side does not name its result; passed,
    with the places logged, when it does."""
    from test_method_statement_rule import SESSION, CombinedJudge, _review, _submitted, whole_answering

    _submitted(ostore, tmp_path)
    _fresh_cache(monkeypatch, tmp_path, "red")
    red = CombinedJudge(whole_verdict_for=whole_answering(M.NO_RESULT, place=M.CUSTOMER_SIDE))

    refused = _review(ostore, red)

    assert not refused.ok
    assert "customer side" in refused.detail and "never names the result" in refused.detail
    [customer_text] = [text for place, text in red.calls if place == M.CUSTOMER_SIDE]
    assert "acceptance check A1" in customer_text, "the judge read the acceptance checks with the side"

    _fresh_cache(monkeypatch, tmp_path, "green")
    quote = "cutting a release"
    green = CombinedJudge(whole_verdict_for=whole_answering(
        M.RESULT_NAMED, place=M.CUSTOMER_SIDE, remarks=[{"quote": quote, "verdict": M.METHOD, "reason": "stub"}]))

    assert _review(ostore, green).ok
    remarks = [h for h in ostore.load(SESSION).history if h["event"] == "method_statement_remark"]
    assert [(r["place"], r["verdict"], r["quote"]) for r in remarks] == [(M.CUSTOMER_SIDE, M.METHOD, quote)]


def test_brief_stops_without_result_and_reports_places(tmp_path, monkeypatch):
    from test_method_statement_rule import _plan_file

    doc = load_plan(_plan_file(tmp_path))
    text = M.brief_whole_text(doc, 1)
    quote = text.split(": ", 1)[1].splitlines()[0]
    assert quote

    _fresh_cache(monkeypatch, tmp_path, "red")
    red = WholeJudge(M.NO_RESULT)
    defects = render.brief_site_defects(doc, 1, runner=red)
    assert len(defects) == 1 and "stage 1 brief" in defects[0] and "never names the result" in defects[0]
    assert render.brief_site_remarks(doc, 1, runner=red) == []
    assert {place for place, _ in red.calls} == {M.BRIEF} and red.calls[0][1] == text

    _fresh_cache(monkeypatch, tmp_path, "green")
    green = WholeJudge(M.RESULT_NAMED, remarks=[{"quote": quote, "verdict": M.HOW_BUILT, "reason": "stub"}])
    assert render.brief_site_defects(doc, 1, runner=green) == []
    [line] = render.brief_site_remarks(doc, 1, runner=green)
    assert "stage 1 brief" in line and quote in line and "states how the product is built" in line


def test_description_stops_without_result_and_reports_places(tmp_path, monkeypatch):
    from test_stage_order_subplan import HOW_BUILT_TEXT, _described_doc

    doc = _described_doc(expected_result_image=HOW_BUILT_TEXT)
    text = M.description_whole_text(doc, 1)

    _fresh_cache(monkeypatch, tmp_path, "red")
    red = WholeJudge(M.NO_RESULT)
    defects = render.stage_description_site_defects(doc, 1, runner=red)
    assert len(defects) == 1 and "stage 1 description" in defects[0]
    assert "never names the result" in defects[0]
    assert render.stage_description_site_remarks(doc, 1, runner=red) == []
    assert {place for place, _ in red.calls} == {M.STAGE_DESCRIPTION} and red.calls[0][1] == text

    _fresh_cache(monkeypatch, tmp_path, "green")
    green = WholeJudge(M.RESULT_NAMED,
                       remarks=[{"quote": HOW_BUILT_TEXT, "verdict": M.HOW_BUILT, "reason": "stub"}])
    assert render.stage_description_site_defects(doc, 1, runner=green) == []
    [line] = render.stage_description_site_remarks(doc, 1, runner=green)
    assert "stage 1 description" in line and HOW_BUILT_TEXT in line


def test_executor_side_and_question_keep_statement_judge(ostore, tmp_path, monkeypatch):  # noqa: F811
    """The executor's side of an order and a question to the user are read statement by statement, by
    the statement judge's own prompt, rule and model, and a method there stops as before."""
    from test_method_statement_rule import (
        CombinedJudge, Judge, _premise_session, _raise_question, _review, answering,
    )

    _fresh_cache(monkeypatch, tmp_path, "cache")
    models = []
    real = GJ.host_llm.build_launch_argv

    def recording(host, model, **kw):
        models.append(model)
        return real(host, model, **kw)

    monkeypatch.setattr(GJ.host_llm, "build_launch_argv", recording)
    prompts = []

    class Recording:
        def __init__(self, inner):
            self.inner = inner

        def __call__(self, argv, timeout=None, stdin=None):
            prompts.append(stdin)
            return self.inner(argv, timeout=timeout, stdin=stdin)

    _premise_session(ostore, tmp_path)

    refused = _review(ostore, Recording(CombinedJudge(answering(M.METHOD, place=M.EXECUTOR_SIDE))))

    assert not refused.ok and "states a method" in refused.detail
    executor = [p for p in prompts if f"place `{M.EXECUTOR_SIDE}`" in p]
    assert executor and all("Statement:\n" in p and "Text:\n" not in p for p in executor)
    assert all(M.RULE_TEXT in p and M.WHOLE_RULE_TEXT not in p for p in executor)

    prompts.clear()
    models.clear()
    refused = _raise_question(ostore, Recording(Judge(answering(M.METHOD, place=M.QUESTION))),
                              question="Should we use a queue with two workers?")

    assert not refused.ok and "question refused before it reaches the user" in refused.detail
    assert prompts and all("Statement:\n" in p and M.RULE_TEXT in p for p in prompts)
    assert models and set(models) == {GJ._JUDGE_MODEL}


def test_old_form_order_stays_unjudged(ostore, tmp_path, monkeypatch):  # noqa: F811
    """An order in the old form, and a plan on one, give the judge no text: nothing is asked."""
    from agentctl.state import Order
    from test_method_statement_rule import CombinedJudge, _draft, _plan_file, _review, _start

    _fresh_cache(monkeypatch, tmp_path, "cache")
    judge = CombinedJudge(whole_verdict_for=lambda place, text: (M.NO_RESULT, []))
    assert M.order_whole_text(Order()) == "" and M.order_conditions_text(Order()) == ""
    assert M.whole_site_findings("customer side", M.CUSTOMER_SIDE, "", runner=judge) == ([], [])

    _start(ostore)
    assert _review(ostore, judge, target=str(_draft(tmp_path, omit=("customer_side",)))).ok

    doc = load_plan(_plan_file(tmp_path, two_sided=False))
    assert M.brief_whole_text(doc, 1) == "" and M.description_whole_text(doc, 1) == ""
    assert render.brief_site_defects(doc, 1, runner=judge) == []
    assert render.stage_description_site_defects(doc, 1, runner=judge) == []
    assert judge.calls == []


NEW_FORM_PLAN = """\
[meta]
task_id = "T-1"
goal = ""
done_criterion = ""

[meta.order]
customer_id = "c1"
customer = "a customer"

[meta.order.customer_side]
step = "cutting a release"
missing = "a command that tags it"
product = "the release command"
criterion_type = "measurable"

[[meta.order.customer_side.checks]]
id = "A1"
kind = "mediated"
text = "the tag shows in the release list"
reason = "the list is what the customer reads"

[[meta.order.binding_conditions]]
id = "B1"
text = "no change to the release branch"

[[stage]]
index = 1
title = "the release command"
executor = "in_thread"
place = "the release engine"
expected_result_image = "a release is tagged"
done_criterion = "the tag exists"

[[stage.binding_conditions]]
id = "C1"
text = "the build host runs Linux"
"""


def _evaluator():
    spec = importlib.util.spec_from_file_location("method_statement_eval", SCRIPTS / "method-statement-eval.py")
    ev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ev)
    return ev


def _eval_main(ev, *argv, runner=None) -> int:
    return ev.main([str(a) for a in argv], runner=runner, out=io.StringIO())


def test_engine_and_measure_read_the_same_text(tmp_path):
    """The measure collects, for an order and for a stage description, the very text and conditions
    the engine hands the judge."""
    import tomllib

    from agentctl import plan as plan_mod

    ev = _evaluator()
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "a.toml").write_text(NEW_FORM_PLAN, encoding="utf-8")
    doc = plan_mod.parse_plan(tomllib.loads(NEW_FORM_PLAN))

    rows = {}
    for kind in ("orders", "stage-descriptions"):
        out = tmp_path / f"{kind}.jsonl"
        assert _eval_main(ev, "whole-collect", "--kind", kind, "--archive", archive, "--out", out,
                          "--digest-file", tmp_path / f"{kind}.sha256") == 0
        [rows[kind]] = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line]

    assert ev._whole_text("orders", rows["orders"]) == M.order_whole_text(doc.meta.order)
    assert "kind: mediated" in ev._whole_text("orders", rows["orders"])
    assert rows["orders"]["conditions"] == M.order_conditions_text(doc.meta.order) != ""
    assert ev._whole_text("stage-descriptions", rows["stage-descriptions"]) == M.description_whole_text(doc, 1)
    assert rows["stage-descriptions"]["conditions"] == M.stage_conditions_text(doc, 1) != ""


# --- the second answer: an order's customer side, a stage's requirement ---------------------------


def _side(order) -> dict:
    """The customer's-side fields of `order`, as the order review names them."""
    return M.side_of(M.CUSTOMER_SIDE, {s.label: s.text for s in M.customer_side_whole_statements(order, ())})


def _order_findings(order, judge, cache=None):
    return M.whole_site_findings("customer side", M.CUSTOMER_SIDE, M.order_whole_text(order),
                                 conditions=M.order_conditions_text(order), side=_side(order), runner=judge,
                                 cache=cache)


def test_side_quote_outside_named_fields_does_not_stop():
    """A passage quoted against the customer's side that stands in an acceptance check, not in its step,
    missing or product, is a remark, not a stop; the same answer quoting the product stops."""
    order = _order()
    elsewhere = WholeJudge(side=(False, ["the command tags a release"]))

    found, remarks = _order_findings(order, elsewhere)

    assert found == []
    assert [(r.verdict, r.quote) for r in remarks] == [(M.SIDE_NOT_FREE, "the command tags a release")]

    found, _ = _order_findings(order, WholeJudge(side=(False, ["the release command"])))
    assert [(f.verdict, f.reason) for f in found] == [(M.SIDE_NOT_FREE, 'customer side product: "the release command"')]


def test_order_review_refuses_pass_on_side_not_free(ostore, tmp_path, monkeypatch):  # noqa: F811
    """The order review's `pass` is refused when the customer's side is not free and its step is quoted,
    with its own line naming the way out; with that side free it passes."""
    from test_method_statement_rule import CombinedJudge, _review, _submitted

    _submitted(ostore, tmp_path)
    _fresh_cache(monkeypatch, tmp_path, "red")
    refused = _review(ostore, CombinedJudge(side_for=lambda text: (False, ["cutting a release"])))

    assert not refused.ok
    assert "customer side step" in refused.detail and "cutting a release" in refused.detail
    assert "prescribes the executor's means" in refused.detail
    assert "move the means, the way of working or the build into a named binding condition" in refused.detail

    _fresh_cache(monkeypatch, tmp_path, "green")
    assert _review(ostore, CombinedJudge()).ok


DIRECTION = "split cli.py into per-group modules"
STAGE_SITES = ((render.brief_site_findings, render.brief_site_remarks, M.BRIEF),
               (render.stage_description_site_findings, render.stage_description_site_remarks, M.STAGE_DESCRIPTION))


def _directed_doc(field=None):
    """A described stage whose `field` directs the executor, beside a binding condition."""
    from test_stage_order_subplan import _described_doc

    condition = {"id": "BCZETA9", "text": BINDING_TEXT, "set_by": "user"}
    return _described_doc(binding_conditions=[condition], **({field: f"a tagged release; {DIRECTION}"} if field else {}))


def test_brief_and_description_get_their_own_second_answer(tmp_path, monkeypatch):
    """A brief and a stage description are asked, about their title, place and result, whether the
    parent directs the executor's work: another question than the one an order is asked. Free, it stops
    nothing; left out of the reply, the text is unread."""
    from test_method_statement_rule import _plan_file

    _fresh_cache(monkeypatch, tmp_path, "cache")
    judge = WholeJudge()
    assert render.brief_site_defects(load_plan(_plan_file(tmp_path)), 1, runner=judge) == []
    assert render.stage_description_site_defects(_directed_doc(), 1, runner=judge) == []
    _order_findings(_order(), judge)

    brief_alone, brief, description_alone, description, order = judge.prompts
    assert [place for place, _ in judge.calls] == [M.BRIEF] * 2 + [M.STAGE_DESCRIPTION] * 2 + [M.CUSTOMER_SIDE]
    assert [prompt.count(SIDE_ASKED) for prompt in judge.prompts] == [0, 1, 0, 1, 1]
    for alone in (brief_alone, description_alone):
        assert "directs the executor" not in alone and "customer_side" not in alone
    assert "The fields `stage 1 title`, `stage 1 place`, `stage 1 result` of the text" in description
    for asked in (brief, description):
        assert "directs the executor" in asked and "the customer's side of an order" not in asked
    assert "directs the executor" not in order and "the customer's side of an order" in order

    _fresh_cache(monkeypatch, tmp_path, "left-out")
    for findings, _, place in STAGE_SITES:
        [finding] = findings(_directed_doc(), 1, runner=WholeJudge(side=None))
        assert (finding.verdict, finding.place) == (M.COULD_NOT_READ, place)


class _ApartJudge:
    """Answers the request without the second question as `alone`, the one with it as `beside`."""

    def __init__(self, alone: WholeJudge, beside: WholeJudge):
        self.alone, self.beside = alone, beside

    def __call__(self, argv, timeout=None, stdin=None):
        return (self.beside if SIDE_ASKED in stdin else self.alone)(argv, timeout=timeout, stdin=stdin)


APART_PLACES = pytest.mark.parametrize("place", [M.BRIEF, M.STAGE_DESCRIPTION])
APART_TEXT = f"brief: The command tags a release. For that, {DIRECTION}."


def _apart(place, judge, cache=None):
    side = M.side_of(place, {"brief": APART_TEXT})
    return M.judge_text(APART_TEXT, place, side=side, runner=judge, cache=cache)


@APART_PLACES
def test_verdict_and_remarks_come_from_the_request_without_the_second_question(place):
    remark = {"quote": "The command tags a release", "verdict": M.METHOD, "reason": "beside"}
    judge = _ApartJudge(WholeJudge(), WholeJudge(M.NO_RESULT, remarks=[remark], side=(False, [DIRECTION])))

    reply = _apart(place, judge)

    assert (reply["verdict"], reply["remarks"]) == (M.RESULT_NAMED, [])
    assert reply["side"]["stops"] is True
    assert (len(judge.alone.calls), len(judge.beside.calls)) == (1, 1)


@APART_PLACES
@pytest.mark.parametrize("alone", [WholeJudge(M.NO_RESULT), WholeJudge(fail=True)], ids=["no-result", "unread"])
def test_second_question_is_asked_only_of_a_named_result(place, alone):
    judge = _ApartJudge(alone, WholeJudge(side=(False, [DIRECTION])))

    reply = _apart(place, judge)

    assert reply["verdict"] in (M.NO_RESULT, M.COULD_NOT_READ) and reply["side"] is None
    assert judge.beside.calls == []


@APART_PLACES
def test_unread_second_answer_leaves_the_text_unread(place, tmp_path):
    """The first reading is stored all the same: the next attempt asks the second question alone."""
    unread = _apart(place, _ApartJudge(WholeJudge(), WholeJudge(fail=True)), cache=tmp_path)
    again = _ApartJudge(WholeJudge(), WholeJudge())

    assert unread["verdict"] == M.COULD_NOT_READ
    assert _apart(place, again, cache=tmp_path)["verdict"] == M.RESULT_NAMED
    assert (len(again.alone.calls), len(again.beside.calls)) == (0, 1)


def test_direction_to_the_executor_stops_a_brief_and_a_description(tmp_path, monkeypatch):
    """A direction quoted from the title, place or result stops a stage whose result is named, with its
    own way out. Quoted from another field it is a remark; found only in a binding condition, or
    nowhere, it is neither."""
    judge = WholeJudge(side=(False, [DIRECTION]))
    for findings, remarks, place in STAGE_SITES:
        for field in ("title", "place", "expected_result_image"):
            _fresh_cache(monkeypatch, tmp_path, f"{place}-{field}")
            [finding] = findings(_directed_doc(field), 1, runner=judge)
            assert (finding.verdict, finding.place) == (M.SIDE_NOT_FREE, place), field
            assert DIRECTION in finding.reason and M.is_defect(finding.verdict, finding.place)
            line = M.defect_line(finding)
            assert "directs the executor" in line and "leave the way to it to the executor's sub-plan" in line
            assert "customer" not in line
            assert remarks(_directed_doc(field), 1, runner=judge) == []

        _fresh_cache(monkeypatch, tmp_path, f"{place}-elsewhere")
        assert findings(_directed_doc("done_criterion"), 1, runner=judge) == []
        [line] = remarks(_directed_doc("done_criterion"), 1, runner=judge)
        assert DIRECTION in line and "quoted as a direction to the executor" in line

        for quote in (BINDING_TEXT, "a passage that stands nowhere"):
            _fresh_cache(monkeypatch, tmp_path, f"{place}-{quote[:4]}")
            absent = WholeJudge(side=(False, [quote]))
            assert findings(_directed_doc(), 1, runner=absent) == []
            assert remarks(_directed_doc(), 1, runner=absent) == []


def test_free_brief_is_asked_about_its_whole_text():
    """A brief written as one free text has no named fields, or blank ones: a direction anywhere in it
    stops it."""
    text = f"The command tags a release. For that, {DIRECTION}."
    side = M.side_of(M.STAGE_DESCRIPTION, {"stage 1 title": " ", "brief": text})

    [finding], _ = M.whole_site_findings("the brief", M.STAGE_DESCRIPTION, text, side=side,
                                         runner=WholeJudge(side=(False, [DIRECTION])))

    assert side == {"brief": text}
    assert finding.verdict == M.SIDE_NOT_FREE


def test_another_second_question_is_read_afresh(tmp_path, monkeypatch):
    """A stored reading answers the question it was asked: under another wording of it the same text is
    asked again."""
    doc = _directed_doc()
    _fresh_cache(monkeypatch, tmp_path, "cache")
    render.brief_site_findings(doc, 1, runner=WholeJudge())
    served = WholeJudge(fail=True)
    assert render.brief_site_findings(doc, 1, runner=served) == [] and served.calls == []

    monkeypatch.setitem(M._SIDES, M.BRIEF, replace(M._SIDES[M.BRIEF], block="Another question about {labels}.\n\n"))
    again = WholeJudge(stdout="{}")
    render.brief_site_findings(doc, 1, runner=again)
    assert len(again.calls) >= 1


def test_method_in_binding_condition_does_not_stop():
    """A quote that stands only in a binding condition, which the judge reads beside the text, is in no
    field of the text: it is dropped, and the answer not free is left unconfirmed."""
    reply = M.judge_text(M.order_whole_text(_order()), M.CUSTOMER_SIDE,
                         conditions=M.order_conditions_text(_order()), side=_side(_order()),
                         runner=WholeJudge(side=(False, [BINDING_TEXT])))

    assert reply["side"]["stops"] is False and reply["side"]["quotes"] == [] and reply["side"]["elsewhere"] == []
    assert reply["side"]["unconfirmed"] is True
    assert _order_findings(_order(), WholeJudge(side=(False, [BINDING_TEXT]))) == ([], [])


def test_side_not_free_without_field_quote_is_unconfirmed():
    reply = M.judge_text(M.order_whole_text(_order()), M.CUSTOMER_SIDE, side=_side(_order()),
                         runner=WholeJudge(side=(False, [])))

    assert reply["side"] == {"free": False, "stops": False, "unconfirmed": True, "quotes": [], "elsewhere": []}
    assert _order_findings(_order(), WholeJudge(side=(False, []))) == ([], [])


def test_order_reply_without_second_answer_is_unread():
    """Where the second answer was asked, a reply that leaves it out is unreadable: a stop at the order."""
    order = _order()

    reply = M.judge_text(M.order_whole_text(order), M.CUSTOMER_SIDE, side=_side(order),
                         runner=WholeJudge(side=None))

    assert reply["verdict"] == M.COULD_NOT_READ
    [finding], _ = _order_findings(order, WholeJudge(side=None))
    assert finding.verdict == M.COULD_NOT_READ and M.is_defect(finding.verdict, finding.place)


def test_other_named_fields_are_read_afresh(tmp_path):
    """The stored verdict rests on the fields named as the customer's side: the same text with other
    named fields is asked again, never served from the cache."""
    order = _order()
    text = M.order_whole_text(order)
    M.judge_text(text, M.CUSTOMER_SIDE, side=_side(order), runner=WholeJudge(), cache=tmp_path)

    other = {**_side(order), "customer side product": "another product"}
    again = WholeJudge(side=(False, ["the release command"]))
    reply = M.judge_text(text, M.CUSTOMER_SIDE, side=other, runner=again, cache=tmp_path)

    assert again.calls, "other named fields forced a fresh call"
    assert reply["side"]["free"] is False

    same = WholeJudge(fail=True)
    assert M.judge_text(text, M.CUSTOMER_SIDE, side=_side(order), runner=same, cache=tmp_path)["side"]["free"]
    assert same.calls == []


def _reply_judge(**customer_side) -> WholeJudge:
    """A judge whose reply names a result and carries exactly `customer_side`, whatever its shape."""
    return WholeJudge(stdout=json.dumps({"verdict": M.RESULT_NAMED, "reason": "", "remarks": [],
                                         "customer_side": customer_side}))


def test_order_reply_requires_a_list_of_string_quotes():
    """A second answer whose quotes are absent or are not all strings is unreadable: no number becomes
    a quote. An empty list and a list of strings are read. A reply whose own verdict is that it could not
    read the text credits no second answer."""
    order = _order(step="cutting release 1")

    for malformed in ({"free": False}, {"free": True}, {"free": False, "quotes": [1]},
                      {"free": False, "quotes": ["cutting release 1", 1]}, {"free": False, "quotes": [None]},
                      {"free": False, "quotes": None}, {"free": False, "quotes": "cutting release 1"},
                      {"free": "false", "quotes": []}):
        [finding], remarks = _order_findings(order, _reply_judge(**malformed))
        assert finding.verdict == M.COULD_NOT_READ and remarks == [], malformed

    assert _order_findings(order, _reply_judge(free=True, quotes=[])) == ([], [])
    assert _order_findings(order, _reply_judge(free=False, quotes=[])) == ([], [])
    [finding], _ = _order_findings(order, _reply_judge(free=False, quotes=["cutting release 1"]))
    assert finding.verdict == M.SIDE_NOT_FREE

    found, remarks = _order_findings(order, WholeJudge(M.COULD_NOT_READ, side=(False, ["cutting release 1"])))
    assert [f.verdict for f in found] == [M.COULD_NOT_READ] and remarks == []


def test_order_cache_reuses_only_eligible_readings(tmp_path):
    """A malformed reply is never served again and a valid one is; other field labels are another
    question; an entry stored before quotes had to be strings is read afresh."""
    order = _order()
    text, side = M.order_whole_text(order), _side(order)

    def ask(judge, side=side):
        return M.judge_text(text, M.CUSTOMER_SIDE, side=side, runner=judge, cache=tmp_path)

    old_inputs = json.dumps({
        "whole": True, "text": text, "place": M.CUSTOMER_SIDE, "conditions": "", "rule": M.WHOLE_RULE_TEXT,
        "prompt": M._WHOLE_PROMPT, "model": GJ._WHOLE_JUDGE_MODEL, "side": side, "side_block": M._SIDE_BLOCK,
    }, sort_keys=True)
    old_digest = hashlib.sha256(old_inputs.encode("utf-8")).hexdigest()
    converted = {"free": False, "stops": True, "unconfirmed": False, "elsewhere": [],
                 "quotes": [{"field": "customer side step", "quote": "1"}]}
    GJ._cache_write(tmp_path, old_digest, {
        "status": "ok", "digest": old_digest, "inputs": old_inputs, "verdict": M.RESULT_NAMED, "reason": "",
        "remarks": [], "unverified": 0, "side": converted})

    malformed = _reply_judge(free=False, quotes=[1])
    assert ask(malformed)["verdict"] == M.COULD_NOT_READ
    assert malformed.calls, "the entry stored by the earlier contract is not an answer to this one"

    valid = WholeJudge(side=(False, ["the release command"]))
    fresh = ask(valid)
    assert valid.calls and fresh["side"]["stops"]
    assert ask(WholeJudge(fail=True)) == fresh

    renamed = {label.replace("product", "result"): body for label, body in side.items()}
    assert set(renamed) != set(side) and list(renamed.values()) == list(side.values())
    again = WholeJudge()
    assert ask(again, side=renamed)["side"]["free"] and again.calls


def test_order_review_and_measurement_agree_on_customer_fields(ostore, tmp_path, monkeypatch):  # noqa: F811
    """The order review command and the measuring run put one new-form order to the judge in the same
    words, and one reply stops, is kept as a remark, or is unconfirmed at both."""
    from test_method_statement_rule import SESSION, CombinedJudge, _review, _submitted

    ev = _evaluator()
    _submitted(ostore, tmp_path)
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "order.toml").write_bytes((tmp_path / "draft.toml").read_bytes())
    collected = tmp_path / "set.jsonl"
    assert _eval_main(ev, "whole-collect", "--kind", "orders", "--archive", archive, "--out", collected,
                      "--digest-file", tmp_path / "sets.sha256") == 0

    class Recording(CombinedJudge):
        def __init__(self, quotes):
            super().__init__(side_for=lambda text: (False, quotes))
            self.whole_prompts = []

        def __call__(self, argv, timeout=None, stdin=None):
            if SIDE_ASKED in stdin:
                self.whole_prompts.append(stdin)
            return super().__call__(argv, timeout, stdin)

    cases = [(["the release command"], [("customer side product", "the release command")], [], False),
             (["customer side step: cutting a release"],
              [("customer side step", "customer side step: cutting a release")], [], False),
             (["the command tags a release"], [], ["the command tags a release"], True),
             (["a passage that is in no part of the order"], [], [], True), ([], [], [], True)]
    for number, (quotes, stopped_on, kept, unconfirmed) in enumerate(cases):
        _fresh_cache(monkeypatch, tmp_path, f"cache-{number}")
        logged = len(ostore.load(SESSION).history)
        reviewed, measured = Recording(quotes), Recording(quotes)
        directive = _review(ostore, reviewed)
        result = tmp_path / f"result-{number}.json"
        assert _eval_main(ev, "whole-run", "--kind", "orders", "--set", collected, "--runs", "1", "--max-calls",
                          "2", "--out", result, runner=measured) == 0

        assert len(reviewed.whole_prompts) == 1 and reviewed.whole_prompts == measured.whole_prompts
        [reading] = json.loads(result.read_text(encoding="utf-8"))["readings"]
        assert directive.ok is not bool(stopped_on)
        assert reading["stops"] == [bool(stopped_on)] and reading["unconfirmed"] == [unconfirmed]
        assert [(q["field"], q["quote"]) for q in reading["quotes"][0]] == stopped_on
        assert all(quote in directive.detail for _, quote in stopped_on)
        assert [r["quote"] for r in reading["remarks"][0]] == kept
        if directive.ok:
            entries = ostore.load(SESSION).history[logged:]
            assert [e["quote"] for e in entries if e.get("event") == "method_statement_remark"] == kept


def test_side_quote_with_field_label_is_found():
    """A quote copied with its field's label in front is looked for without the label."""
    found, _ = _order_findings(_order(), WholeJudge(side=(False, ["customer side missing: a command that tags it"])))

    assert [(f.verdict, f.reason) for f in found] == [
        (M.SIDE_NOT_FREE, 'customer side missing: "customer side missing: a command that tags it"')]
