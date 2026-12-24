"""Check prefix selection with synthetic scores independent of today's corpus."""
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "memory-retrieval-calibrate.py"
spec = importlib.util.spec_from_file_location("memory_retrieval_calibrate", SCRIPT)
cal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cal)


def _row(length, context, en, ru):
    return dict(body_prefix_chars=length, recall_with_cutoff=context, short_en=en, short_ru=ru)


def test_balanced_recall_weights_samples_and_languages():
    assert cal.balanced_recall(_row(500, 1, 0, 0)) == 0.5
    assert cal.balanced_recall(_row(500, 0, 1, 0)) == 0.25
    assert cal.balanced_recall(_row(500, 0, 0, 1)) == 0.25


def test_increases_in_incident_hits_do_not_hide_lower_short_recall():
    small = _row(500, 0.2, 1.0, 1.0)
    long = _row(8000, 0.4, 0.6, 0.4)
    assert cal.choose_prefix([long, small]) == small
    assert cal.choose_prefix([_row(1500, 0.21, 1, 1), small]) == small
    better = _row(2000, 0.4, 1, 1)
    assert cal.choose_prefix([small, better]) == better


def test_missing_short_control_target_cannot_silently_lower_the_score(monkeypatch):
    monkeypatch.setattr(cal, "SHORT_TASKS", (("lost-target", "question", "question"),))
    with pytest.raises(ValueError, match="lost-target"):
        cal.short_recall([], {}, cal.load_hook(), 500, 0)


def test_calibration_uses_the_live_preprocessing_for_both_languages():
    hook = cal.load_hook()
    for _, en, ru in cal.SHORT_TASKS:
        for text in (en, ru):
            assert hook.MIN_QUERY_TOKENS <= len(hook.query_terms(text)) <= hook.QUERY_TERM_CAP
    for prompt in cal.NEGATIVE_PROMPTS:
        assert len(hook.query_terms(prompt)) >= hook.MIN_QUERY_TOKENS
