"""Tests for the opt-in keep list (`reaper.opt_in.keep_sessions`).

Hermetic: every case reads a scratch opt-in file passed by path; nothing on this
machine is read. None — keep every session — is the answer for an absent key, an
unreadable file, malformed TOML and any non-id element; ids come back in the scope
registry's ``_safe`` form.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reaper import opt_in  # noqa: E402
from session_scope import registry  # noqa: E402


@pytest.fixture
def opt_in_file(tmp_path) -> Path:
    return tmp_path / "opt-in.toml"


def test_absent_key_keeps_every_session(opt_in_file):
    opt_in_file.write_text("[params.core-session-state]\nretention_days = 30\n", encoding="utf-8")
    assert opt_in.keep_sessions(opt_in_file) is None


def test_empty_list_keeps_nothing_named(opt_in_file):
    opt_in_file.write_text("keep_sessions = []\n", encoding="utf-8")
    assert opt_in.keep_sessions(opt_in_file) == []


def test_list_with_ids_in_safe_form(opt_in_file):
    opt_in_file.write_text(
        'keep_sessions = ["abc-123_x", "DEF_456-y"]\n[params.core-session-state]\nretention_days = 3\n',
        encoding="utf-8",
    )
    assert opt_in.keep_sessions(opt_in_file) == [
        registry._safe("abc-123_x"), registry._safe("DEF_456-y"),
    ]


def test_non_id_element_keeps_every_session(opt_in_file):
    opt_in_file.write_text('keep_sessions = ["abc-123", "a.b"]\n', encoding="utf-8")
    assert opt_in.keep_sessions(opt_in_file) is None


def test_non_string_element_keeps_every_session(opt_in_file):
    opt_in_file.write_text("keep_sessions = [\"abc-123\", 7]\n", encoding="utf-8")
    assert opt_in.keep_sessions(opt_in_file) is None


def test_unreadable_file_keeps_every_session(tmp_path):
    assert opt_in.keep_sessions(tmp_path / "absent-opt-in.toml") is None


def test_malformed_toml_keeps_every_session(opt_in_file):
    opt_in_file.write_bytes(b"keep_sessions = [not toml]\n\x00")
    assert opt_in.keep_sessions(opt_in_file) is None