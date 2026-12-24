"""The publication gate and the resolution gate of a linked child read, beside the child's
own transcript, the transcript of the conversation that drives the child.

The driving conversation is found in one of two ways, and every test names the way it uses:

* way 1 -- the bindings of the child name, beside the child's own conversation, the driving
  conversation (``record_drive(<driver>, <child>)``);
* way 2 -- the bindings of the child name none, and the bindings of the parent session that the
  child's ``parent_link`` names tie a conversation to that parent
  (``record_drive(<driver>, <parent>)``).

When neither holds, the child is driven by no conversation and both gates read only the
child's own transcript. Every session, binding and transcript is built in a temporary store;
no living session is named. The lookups are those of ``lib.engine_session_binding``, imported
above, and a test fails on the gate's answer when a lookup lacks the behaviour it names.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli, cli_final, cli_plan
from agentctl.store import FileStateStore
from lib import ask_evidence, engine_session_binding, writer_pass
from test_present_plan_writer_gate import _assistant, _edit, _witness, _write
from test_resolution_ask_marker_gate import (
    answer_entry,
    ask_entry,
    to_resolution,
    transcript_path,
    verified_at,
)

CHILD = "linked-child"
SIBLING = "linked-sibling"
PARENT = "parent-root"
DRIVER = "driving-conversation"
OTHER = "other-session"
DRIVE_AT = dt.datetime(2026, 12, 18, tzinfo=dt.timezone.utc)
CHILD_MARKER = f"[resolution-ask:{CHILD}]"
SIBLING_MARKER = f"[resolution-ask:{SIBLING}]"
RENDERING = "Summary of the plan.\n[stage 1] Scaffold module\nbody1\n"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """One temporary agent home that holds the state store, the bindings and the transcripts."""
    root = tmp_path / "home"
    monkeypatch.setenv("HOME", str(tmp_path / "fakehome"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(root))
    monkeypatch.delenv("AGENTCTL_RESOLUTION_ASK_GATE", raising=False)
    monkeypatch.delenv(writer_pass.OVERRIDE_ENV, raising=False)
    (root / "projects" / "proj").mkdir(parents=True)
    return tmp_path


def _store(home) -> FileStateStore:
    return FileStateStore(home / "home" / "agentctl" / "state")


def _link(store: FileStateStore, sid: str, parent: str = PARENT) -> None:
    state = store.load(sid)
    state.parent_link = {"parent_session": parent, "stage_index": 2, "norm_digest": "0" * 64,
                         "grants": [], "depth": 1}
    store.save(state)


def _linked_at_resolution(home, sid: str):
    """A linked child at RESOLUTION; returns its store and its verify-final stamp."""
    store = _store(home)
    to_resolution(store, sid)
    _link(store, sid)
    return store, verified_at(store, sid)


def _bound(home, sid: str, text: str, *, witness: bool = True) -> None:
    lines = ([_witness()] if witness else []) + [_write(text)]
    write_lines(home, sid, *lines)


def write_lines(home, sid: str, *lines: str) -> Path:
    path = transcript_path(home, sid)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _writer_gate(store: FileStateStore, sid: str, text: str = RENDERING):
    return cli_plan._present_writer_gate(store.load(sid), text, "essence")


def _passes(gate) -> bool:
    writer_gate, refusal = gate
    return refusal is None and writer_gate["outcome"] in ("bound", "allowed")


def _refused(gate) -> bool:
    _writer_gate, refusal = gate
    return refusal is not None and refusal.data["writer_gate"]["outcome"] == "refused"


def _asked(store: FileStateStore, sid: str) -> list[str]:
    directive = cli.cmd_resolve(
        Namespace(session=sid, by="user", quality=5, quality_by="user-confirmed", quality_note=None),
        store=store)
    prefix = cli_final.RESOLUTION_ASK_BLOCKER_PREFIX
    return [b for b in (directive.data.get("blockers") or []) if b.startswith(prefix)]


# --- resolution gate -------------------------------------------------------------------------


def test_resolution_gate_passes_with_an_answer_in_the_childs_own_transcript(home):
    store, verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER, json.dumps({"type": "assistant", "message": {"content": []}}))
    write_lines(home, CHILD, json.dumps(ask_entry("a1", verified + 10, label="Resolve [resolution-ask]")),
                json.dumps(answer_entry("a1", verified + 20)))

    assert _asked(store, CHILD) == []


def test_resolution_gate_passes_with_a_marked_answer_in_the_driving_conversation_way_1(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store, verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER, json.dumps(ask_entry("a1", verified + 10, label=f"Resolve {CHILD_MARKER}")),
                json.dumps(answer_entry("a1", verified + 20)))
    write_lines(home, CHILD, json.dumps({"type": "assistant", "message": {"content": []}}))

    assert _asked(store, CHILD) == []


def test_resolution_gate_passes_with_a_marked_answer_in_the_driving_conversation_way_2(home):
    engine_session_binding.record_drive(DRIVER, PARENT, DRIVE_AT)
    store, verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER, json.dumps(ask_entry("a1", verified + 10, label=f"Resolve {CHILD_MARKER}")),
                json.dumps(answer_entry("a1", verified + 20)))

    assert _asked(store, CHILD) == []


def test_resolution_gate_passes_when_the_marker_stands_in_an_option_description(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store, verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER,
                json.dumps(ask_entry("a1", verified + 10, label="Resolve",
                                     description=f"resolve the child {CHILD_MARKER}")),
                json.dumps(answer_entry("a1", verified + 20)))

    assert _asked(store, CHILD) == []


def test_resolution_gate_refuses_when_neither_conversation_holds_an_answer(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store, verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER, json.dumps(ask_entry("a1", verified + 10, label="Not this one")),
                json.dumps(answer_entry("a1", verified + 20)))

    blockers = _asked(store, CHILD)

    text = " ".join(blockers)
    assert CHILD_MARKER in text
    assert "transcript of the conversation driving this linked child" in text


def test_resolution_gate_refuses_a_driving_conversation_with_no_question_marked_for_the_child(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store, _verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER, json.dumps({"type": "assistant", "message": {"content": []}}))

    blockers = _asked(store, CHILD)

    assert CHILD_MARKER in " ".join(blockers)


def test_an_answer_whose_marker_names_a_sibling_child_does_not_pass(home):
    engine_session_binding.record_drive(DRIVER, PARENT, DRIVE_AT)
    store, verified = _linked_at_resolution(home, CHILD)
    to_resolution(store, SIBLING)
    _link(store, SIBLING)
    write_lines(home, CHILD, _assistant({"type": "text", "text": "plain turn"}))
    write_lines(home, DRIVER, json.dumps(ask_entry("a1", verified + 10, label=f"Resolve {SIBLING_MARKER}")),
                json.dumps(answer_entry("a1", verified + 20)))

    child_blockers = _asked(store, CHILD)
    assert child_blockers, "an answer marked for the sibling child resolved the other child"
    assert SIBLING_MARKER not in " ".join(child_blockers)


def test_the_child_named_by_the_marker_passes_way_2(home):
    engine_session_binding.record_drive(DRIVER, PARENT, DRIVE_AT)
    store, verified = _linked_at_resolution(home, SIBLING)
    write_lines(home, DRIVER, json.dumps(ask_entry("a1", verified + 10, label=f"Resolve {SIBLING_MARKER}")),
                json.dumps(answer_entry("a1", verified + 20)))

    assert _asked(store, SIBLING) == []


def test_an_answer_under_the_bare_marker_in_the_driving_conversation_does_not_pass(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store, verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER, json.dumps(ask_entry("a1", verified + 10, label="Resolve [resolution-ask]")),
                json.dumps(answer_entry("a1", verified + 20)))

    assert _asked(store, CHILD) != []


def test_a_newer_transcript_of_another_session_is_not_read_by_the_resolution_gate(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store, verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER, json.dumps({"type": "assistant", "message": {"content": []}}))
    write_lines(home, OTHER, json.dumps(ask_entry("a1", verified + 10, label=f"Resolve {CHILD_MARKER}")),
                json.dumps(answer_entry("a1", verified + 20)))

    assert _asked(store, CHILD) != []


def test_resolution_gate_refuses_a_child_that_no_conversation_drives_and_reads_no_second_transcript(
        home, monkeypatch):
    store, _verified = _linked_at_resolution(home, CHILD)
    write_lines(home, CHILD, json.dumps({"type": "assistant", "message": {"content": []}}))
    scanned: list = []
    real_scan = cli_final.ask_evidence.ask_after_event
    monkeypatch.setattr(cli_final.ask_evidence, "ask_after_event",
                        lambda path, marker, anchor: scanned.append(path) or real_scan(path, marker, anchor))

    assert _asked(store, CHILD) != []
    assert scanned == [transcript_path(home, CHILD)]
    assert engine_session_binding.driving_transcript_for_session(CHILD) is None


def test_lookup_takes_the_second_way_when_the_first_names_no_transcript(home):
    """The bindings of the child name a conversation of which no transcript is found,
    and the bindings of its parent name one that is found: the conversation of the
    parent's bindings is read, and it is the only second transcript read."""
    engine_session_binding.record_drive(DRIVER, PARENT, DRIVE_AT)
    engine_session_binding.record_drive("conversation-without-transcript", CHILD, DRIVE_AT)
    store, verified = _linked_at_resolution(home, CHILD)
    write_lines(home, DRIVER, json.dumps(ask_entry("a1", verified + 10, label=f"Resolve {CHILD_MARKER}")),
                json.dumps(answer_entry("a1", verified + 20)))
    write_lines(home, CHILD, json.dumps({"type": "assistant", "message": {"content": []}}))

    assert _asked(store, CHILD) == []
    assert engine_session_binding.driving_transcript_for_session(CHILD) == transcript_path(home, DRIVER)


def test_resolution_gate_refuses_a_transcript_that_cannot_be_read(home):
    """The control of item (f): the resolution gate already refuses when the child's own
    transcript cannot be read, before and after the publication gate's order changes."""
    store, _verified = _linked_at_resolution(home, CHILD)
    transcript_path(home, CHILD).mkdir(parents=True)

    assert _asked(store, CHILD) != []


# --- publication gate ------------------------------------------------------------------------



# --- publication gate ------------------------------------------------------------------------


def test_publication_gate_passes_with_a_writers_pass_in_the_childs_own_transcript(home):
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    _bound(home, CHILD, RENDERING)

    assert _passes(_writer_gate(store, CHILD))


def test_publication_gate_passes_with_a_writers_pass_in_the_driving_conversation_way_1(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    _bound(home, DRIVER, RENDERING)
    write_lines(home, CHILD, _assistant({"type": "text", "text": "plain turn"}))

    assert _passes(_writer_gate(store, CHILD))


def test_publication_gate_passes_with_a_writers_pass_in_the_driving_conversation_way_2(home):
    engine_session_binding.record_drive(DRIVER, PARENT, DRIVE_AT)
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    _bound(home, DRIVER, RENDERING)

    assert _passes(_writer_gate(store, CHILD))


def test_publication_gate_refuses_when_neither_transcript_holds_a_writers_pass(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    _bound(home, CHILD, RENDERING, witness=False)
    _bound(home, DRIVER, RENDERING, witness=False)

    assert _refused(_writer_gate(store, CHILD))


def test_publication_gate_refuses_when_the_pass_in_the_driving_conversation_is_bound_to_other_bytes(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    _bound(home, DRIVER, "Summary of another plan.\nbody1\n")
    write_lines(home, CHILD, _assistant({"type": "text", "text": "plain turn"}))

    assert _refused(_writer_gate(store, CHILD))


def test_publication_gate_refuses_a_rendering_whose_bytes_differ_from_the_polished_text(home):
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    write_lines(home, CHILD, _witness(), _edit("a fragment, not the whole rendering"))

    assert _refused(_writer_gate(store, CHILD))


def test_a_newer_transcript_of_another_session_is_not_read_by_the_publication_gate(home):
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    write_lines(home, DRIVER, _assistant({"type": "text", "text": "plain turn"}))
    _bound(home, OTHER, RENDERING)
    write_lines(home, CHILD, _assistant({"type": "text", "text": "plain turn"}))

    assert _refused(_writer_gate(store, CHILD))


# --- preserved behaviour on the code before the change ----------------------------------------


def test_own_transcript_lookup_of_a_session_without_a_driving_conversation_is_unchanged(home):
    own = write_lines(home, "plain-session", _assistant({"type": "text", "text": "plain turn"}))

    assert engine_session_binding.transcript_for_session("plain-session") == own


def test_own_transcript_lookup_of_a_session_with_a_driving_conversation_is_unchanged(home):
    own = write_lines(home, "plain-session", _assistant({"type": "text", "text": "plain turn"}))
    engine_session_binding.record_drive(DRIVER, "plain-session", DRIVE_AT)
    driving = write_lines(home, DRIVER, _assistant({"type": "text", "text": "later turn"}))
    # Two writes in one clock tick carry one mtime, and the tie would pick the first file.
    os.utime(own, (1_700_000_000, 1_700_000_000))
    os.utime(driving, (1_700_000_100, 1_700_000_100))

    assert engine_session_binding.transcript_for_session("plain-session") == driving


def test_publication_gate_refuses_on_a_refusal_read_in_a_readable_transcript(home):
    """A transcript that can be read and holds no witness for the bytes refuses, although
    the driving conversation's transcript cannot be read."""
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    write_lines(home, CHILD, _assistant({"type": "text", "text": "plain turn"}))
    transcript_path(home, DRIVER).mkdir(parents=True)

    assert _refused(_writer_gate(store, CHILD))


def test_publication_gate_passes_when_every_transcript_cannot_be_read_and_none_refuses(home):
    """No transcript can be read and none refuses: the gate passes and names its outcome."""
    engine_session_binding.record_drive(DRIVER, CHILD, DRIVE_AT)
    store = _store(home)
    cli.cmd_start(Namespace(session=CHILD, task="demo", goal="g", done_criterion="dc",
                            criterion_type="measurable", recursion_depth=0), store=store)
    _link(store, CHILD)
    transcript_path(home, CHILD).mkdir(parents=True)
    transcript_path(home, DRIVER).mkdir(parents=True)

    assert _writer_gate(store, CHILD)[0]["outcome"] == "unreadable"


# --- the texts ---------------------------------------------------------------------------------

_REFUSAL = re.compile(r"refuses[^.]*missing evidence[^.]*marker")


def _section(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    finish = text.find(end, begin + len(start))
    assert finish != -1, f"no {end!r} after {start!r}"
    return text[begin:finish]


def _names_marker_linked_child_and_refusal(text: str) -> None:
    assert "[resolution-ask:<engine session id of the child>]" in text
    assert "linked child" in text
    assert _REFUSAL.search(text), "no sentence that names the refusal, the missing evidence and the marker"


def test_claude_md_resolution_section_names_the_marker_of_a_linked_child():
    text = (Path(__file__).resolve().parents[2] / "CLAUDE.md").read_text(encoding="utf-8")
    _names_marker_linked_child_and_refusal(_section(text, "### On task resolution", "\n### "))


def test_engine_manual_resolution_gate_section_names_the_marker_of_a_linked_child():
    text = (Path(__file__).resolve().parents[1] / "agentctl" / "README.md").read_text(encoding="utf-8")
    section = _section(text, "**Resolution ask marker.**", "\n## ")
    _names_marker_linked_child_and_refusal(section)
    assert "driving conversation" in section
