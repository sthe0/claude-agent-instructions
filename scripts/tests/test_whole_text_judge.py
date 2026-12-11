"""`method_statement.judge_text`: the whole-text judge, read all at once rather than statement by
statement.

Difficulty removed: a per-statement judge stopped a customer-side order, a brief or a stage description
on a single method/how-built remark even when the text, taken as a whole, still named its result — the
two misnamed `..._reported`/`..._is_defect` tests in `test_method_statement_rule.py` were the direct
evidence (see `method_statement.py`'s stage-1 principle). `judge_text` fixes the unit of judgment at its
source: it stops only on a text that never names its result at all, or one it could not read, and
carries every method/how-built remark found inside a text that does name its result as a report beside
the verdict, never a second stop.

Every test here stubs the judge's runner; no paid model call is made.
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace

from agentctl import grounding_judge as GJ
from agentctl import method_statement as M

CUSTOMER_TEXT = "the release ships a tagged artifact that the customer can install"
HOW_BUILT_QUOTE = "the release command is a shell script"
NO_RESULT_TEXT = "tags releases automatically from a cron job on the build host"


class WholeJudge:
    """A stand-in for the host-model runner behind `judge_text`: records every (place, text) it is
    shown and always answers with `verdict` and `remarks`, or fails when `fail`."""

    def __init__(self, verdict=M.RESULT_NAMED, *, remarks=None, fail=False, stdout=None):
        self.verdict = verdict
        self.remarks = remarks if remarks is not None else []
        self.fail = fail
        self.stdout = stdout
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
        return SimpleNamespace(returncode=0, stdout=json.dumps(reply), stderr="", timed_out=False)


def test_judge_text_prompt_holds_text_place_and_rule():
    judge = WholeJudge()

    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=judge)

    [(place, text)] = judge.calls
    assert place == M.CUSTOMER_SIDE
    assert text == CUSTOMER_TEXT
    assert M.RULE_TEXT in judge.prompts[0]


def test_judge_text_conditions_are_context_not_judged():
    judge = WholeJudge()

    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, conditions="no change to the release branch", runner=judge)

    prompt = judge.prompts[0]
    assert "no change to the release branch" in prompt
    # the judged text itself (parsed the same way judge_text's own test helper reads it) excludes
    # the conditions block, so the condition text is context around it, not part of it
    [(_, text)] = judge.calls
    assert "no change to the release branch" not in text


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


def test_judge_text_stops_on_no_result():
    judge = WholeJudge(M.NO_RESULT)

    reply = M.judge_text(NO_RESULT_TEXT, M.CUSTOMER_SIDE, runner=judge)

    assert reply["verdict"] == M.NO_RESULT


def test_judge_text_unread_stops_and_is_not_cached(tmp_path):
    judge = WholeJudge(fail=True)

    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=judge, cache=tmp_path)

    assert reply["verdict"] == M.COULD_NOT_READ
    assert not list(tmp_path.glob("*.json"))


def test_judge_text_drops_quote_not_in_text():
    judge = WholeJudge(M.RESULT_NAMED, remarks=[
        {"quote": "a quote never written in the text", "verdict": M.HOW_BUILT, "reason": "stub"}])

    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=judge)

    assert reply["remarks"] == []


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


def test_judge_text_cache_key_changes_with_conditions(tmp_path):
    first = WholeJudge(M.RESULT_NAMED)
    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, conditions="a binding condition", runner=first,
                 cache=tmp_path)

    second = WholeJudge(M.NO_RESULT)
    reply = M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, conditions="a different binding condition",
                         runner=second, cache=tmp_path)

    assert second.calls  # the differing conditions text forced a fresh call, not a cache hit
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


def test_judge_text_uses_a_tier_stronger_than_the_statement_judge(monkeypatch):
    seen = {}

    def fake_build_launch_argv(host, model, *, workspace=None, lean=False, structured_output=False):
        seen["model"] = model
        return ["echo"]

    monkeypatch.setattr(GJ.host_llm, "build_launch_argv", fake_build_launch_argv)
    judge = WholeJudge(M.RESULT_NAMED)

    M.judge_text(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=judge)

    assert seen["model"] == GJ._WHOLE_JUDGE_MODEL
    assert seen["model"] != GJ._JUDGE_MODEL


def test_statement_judge_keeps_its_model_tier(monkeypatch):
    """`judge` (the per-statement judge) is untouched by the new optional `model` parameter on `_ask`:
    with none passed it still launches the statement judge's own tier."""
    seen = {}

    def fake_build_launch_argv(host, model, *, workspace=None, lean=False, structured_output=False):
        seen["model"] = model
        return ["echo"]

    monkeypatch.setattr(GJ.host_llm, "build_launch_argv", fake_build_launch_argv)
    judge = WholeJudge(M.RESULT_NAMED)  # the per-statement prompt's "Statement:\n" marker is absent,
    # but this stub never needs to parse the stdin for this test, only answer it

    def runner(argv, timeout=None, stdin=None):
        return SimpleNamespace(returncode=0, stdout=json.dumps({"verdict": M.NEITHER, "reason": "stub"}),
                                stderr="", timed_out=False)

    M.judge(CUSTOMER_TEXT, M.CUSTOMER_SIDE, runner=runner)

    assert seen["model"] == GJ._JUDGE_MODEL
