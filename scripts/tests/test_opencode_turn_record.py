"""The record of an OpenCode turn holds what the end-of-turn rule asks about, and nothing else.

A record that may be missing something is no record: the rule must hear that the turn is
unknown, never judge what is left of it."""
from __future__ import annotations

import pytest
import test_opencode_gate_bridge as bridge_tests
from test_rules_other_hosts import (
    BEFORE,
    IDLE,
    LAUNCH,
    PLAIN_ASK,
    PROMPT,
    TURN_END,
    WHAT_THE_TURN_HELD,
    _acts,
    _ends,
    _runs,
    _says,
    _turn,
    _writes,
    world,  # noqa: F401
)

from lib import opencode_events as oe
from lib import opencode_rules, opencode_turn


@pytest.fixture
def record(tmp_path):
    return opencode_turn.record_path(tmp_path / "ses_t.jsonl")


def _played(record, history) -> dict | None:
    for name, data in history:
        opencode_turn.note(record, name, data)
    return opencode_turn.read(record)


def _held_by_the_bridge(world):  # noqa: F811
    return opencode_turn.record_path(world.tmp_path / "oc" / "state" / "transcripts" / "ses_t.jsonl")


def _tell_the_bridge(world, history) -> list[dict]:  # noqa: F811
    return [bridge_tests._verdict(bridge_tests._event(world.tmp_path, name, data, [])) for name, data in history]


def test_what_a_call_was_given_and_what_it_brought_is_not_written_down(world):  # noqa: F811
    prompt, *_ = _turn(world, "Look at the picture.")
    prompt[1]["prompt"]["files"] = [{"uri": "data:text/plain,MARK-attachment", "name": "MARK-name"}]
    called = [*_writes(world, world.elsewhere / "MARK-path.txt"),
              *_runs(world, "echo MARK-command"),
              _acts(world, "question", questions=[{"question": "MARK-question"}]),
              _acts(world, "skill", id="MARK-skill"),
              _acts(world, "subagent", agent="MARK-agent", description="d", prompt="MARK-order")]
    ended = [("tool.execute.after", {**data, "status": "completed", "result": {"text": "MARK-output"},
                                     "content": [{"type": "text", "text": "MARK-output"}]})
             for _, data in called]
    _tell_the_bridge(world, [prompt, *called, *ended, _says(world, "Done.")])
    path = _held_by_the_bridge(world)
    turn = opencode_turn.read(path)
    assert turn["said_by_user"] == "Look at the picture." and list(turn["texts"].values()) == ["Done."]
    assert len(turn["calls"]) == len(called)
    assert "MARK" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("content", [None, "", "{", "[]", '{"said_by_user": "x"}',
                                     '{"said_by_user": "x", "calls": {}, "texts": {}}',
                                     '{"said_by_user": null, "calls": [], "texts": {}}'])
def test_without_a_whole_record_the_turn_is_unknown_until_the_next_message(world, record, content):  # noqa: F811
    if content is not None:
        record.write_text(content, encoding="utf-8")
    assert _played(record, [*_runs(world, LAUNCH), _says(world, "Started.")]) is None
    event = opencode_rules.rule_event(TURN_END, _ends(world)[1], "ses_t", opencode_turn.read(record))
    assert event == opencode_rules.rule_event(TURN_END, _ends(world)[1], "ses_t", None)
    assert all(getattr(event, name) is None for name in WHAT_THE_TURN_HELD)
    assert _played(record, _turn(world, PLAIN_ASK)[:1]) == {"said_by_user": PLAIN_ASK, "calls": [], "texts": {}}


@pytest.mark.parametrize("missed", [_runs, _says], ids=["call", "text"])
def test_a_turn_that_missed_a_write_is_given_up(world, record, monkeypatch, missed):  # noqa: F811
    prompt, *_ = _turn(world, PLAIN_ASK)
    _played(record, [prompt])

    def full_disk(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    lost = missed(world, LAUNCH)
    with monkeypatch.context() as patch:
        patch.setattr(oe, "atomic_write", full_disk)
        with pytest.raises(OSError, match="No space left"):
            _played(record, lost if isinstance(lost, list) else [lost])
    assert not record.exists()
    assert _played(record, [_says(world, "Done.")]) is None


def test_an_event_that_brings_nothing_leaves_the_turn_as_it_was(world, record):  # noqa: F811
    before = _played(record, [_turn(world, PLAIN_ASK)[0], *_runs(world, LAUNCH), _says(world, "Started.")])
    empty_prompt = _turn(world, "  ")[0]
    assert _played(record, [_ends(world), _says(world, " "), empty_prompt, ("tool.execute.after", {})]) == before


def test_a_text_reported_again_keeps_its_place_and_wording(world, record):  # noqa: F811
    turn = _played(record, [_turn(world, PLAIN_ASK)[0], _says(world, "First."), _says(world, "Second.", ordinal=1),
                            _says(world, "First, again.")])
    assert list(turn["texts"].values()) == ["First.", "Second."]


def test_a_new_message_leaves_nothing_of_the_turn_before(world, record):  # noqa: F811
    before = [_turn(world, "List the files.")[0], _acts(world, "question", questions=[]), *_runs(world, LAUNCH),
              _says(world, "Started.")]
    assert _played(record, [*before, _turn(world, PLAIN_ASK)[0]]) == {
        "said_by_user": PLAIN_ASK, "calls": [], "texts": {}}


@pytest.mark.parametrize("opened_before_the_record", [False, True])
def test_a_text_of_an_earlier_turn_announced_again_is_no_part_of_this_one(world, opened_before_the_record):  # noqa: F811
    old = _says(world, "Two files.")
    _tell_the_bridge(world, [_turn(world, "List the files.")[0], old])
    if opened_before_the_record:
        _held_by_the_bridge(world).unlink()
    _tell_the_bridge(world, [_turn(world, PLAIN_ASK)[0], _says(world, "Built.", "msg_1"), old])
    assert list(opencode_turn.read(_held_by_the_bridge(world))["texts"].values()) == ["Built."]


@pytest.mark.parametrize("given", [[1], "abc", None])
def test_a_call_whose_input_is_no_object_is_noted_as_one_that_owes_nothing(world, record, given):  # noqa: F811
    name, call = _acts(world, "some_tool")
    turn = _played(record, [_turn(world, PLAIN_ASK)[0], (name, {**call, "input": given})])
    assert [any(value for key, value in noted.items() if key != "id") for noted in turn["calls"]] == [False]


def test_two_texts_without_an_id_are_two_texts(world, record):  # noqa: F811
    name, data = _says(world, "Same.")
    unnamed = {key: value for key, value in data.items() if key != "assistantMessageID"}
    turn = _played(record, [_turn(world, PLAIN_ASK)[0], (name, unnamed), (name, unnamed)])
    assert list(turn["texts"].values()) == ["Same.", "Same."]


def test_a_second_call_of_the_same_id_does_not_hide_the_first(world, record):  # noqa: F811
    launched, listed = _runs(world, LAUNCH), _runs(world, "ls")
    assert launched[0][1]["id"] == listed[0][1]["id"]
    turn = _played(record, [_turn(world, PLAIN_ASK)[0], *launched, *listed])
    assert [call["long_job"] for call in turn["calls"]] == [True, False]


@pytest.mark.parametrize("refusal", ["by a rule", "by the host"])
def test_a_refused_call_did_not_happen(world, refusal):  # noqa: F811
    [(name, launch)] = _runs(world, LAUNCH)
    if refusal == "by a rule":
        [(name, refused)] = _runs(world, f"echo hi > new.txt; {LAUNCH}", workdir=str(world.canon))
        history = [(name, {**refused, "id": "call_refused"})]
    else:
        refused = {**launch, "id": "call_refused"}
        history = [(name, refused), (oe.REFUSED_EVENT, refused)]
    kept = (BEFORE, _acts(world, "question", questions=[])[1])
    answers = _tell_the_bridge(world, [_turn(world, PLAIN_ASK)[0], kept, *history])
    assert (answers[2]["decision"] == "deny") == (refusal == "by a rule")
    [call] = opencode_turn.read(_held_by_the_bridge(world))["calls"]
    assert call["asked"] and not call["long_job"]


def test_a_turn_goes_on_after_its_end_was_accepted(world):  # noqa: F811
    prompt, *_ = _turn(world, PLAIN_ASK)
    answers = _tell_the_bridge(world, [prompt, _says(world, "Done."), (IDLE, _ends(world)[1]), *_runs(world, LAUNCH),
                                       _says(world, "Started.", "msg_1"), _ends(world)])
    assert [answers[2]["decision"], answers[-1]["decision"]] == ["allow", "deny"]
    assert prompt[0] == PROMPT and opencode_turn.read(_held_by_the_bridge(world))["said_by_user"] == PLAIN_ASK
