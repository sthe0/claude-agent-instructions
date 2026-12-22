"""The rule of how an order is shown to the user (planner policy § Order agreement).

Counts only what can be counted: the place of the rule's paragraph, the
pointer sentence to it, and the two line ceilings the configuration sets.
Whether a shown text is in fact an essence is a reader's judgement and is
deliberately not tested here. Sections are found by their headings, never
by line numbers, so the file runs alike in any checkout of the repository.
"""
import importlib.util
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = REPO_ROOT / "skills/specializations/planner/policy.md"
SKILL_PATH = REPO_ROOT / "skills/specializations/planner/SKILL.md"
LINT_PATH = REPO_ROOT / "scripts/lint-prose-length.py"

ORDER_RULE_PHRASES = ("essence of the order", "not a translation", "edited as a whole")

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")


def _section_body(text: str, heading: str) -> str:
    """Body of the section under `heading`, up to the next heading of the
    same or a higher level. The heading is matched by its text, never by
    a line number."""
    lines = text.splitlines()
    start = None
    level = 0
    for i, line in enumerate(lines):
        m = _HEADING_RE.match(line)
        if not m:
            continue
        if start is None:
            if m.group(2) == heading:
                start = i
                level = len(m.group(1))
        elif len(m.group(1)) <= level:
            return "\n".join(lines[start + 1 : i])
    if start is None:
        raise AssertionError(f"heading not found: {heading}")
    return "\n".join(lines[start + 1 :])


def _paragraphs(section: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", section) if p.strip()]


def _sentences(section: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", section.replace("\n", " "))


def _load_lint_module():
    spec = importlib.util.spec_from_file_location("lint_prose_length", LINT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_policy_order_agreement_holds_the_showing_rule_paragraph():
    section = _section_body(POLICY_PATH.read_text(encoding="utf-8"), "Order agreement")
    assert any(
        all(phrase in paragraph for phrase in ORDER_RULE_PHRASES)
        for paragraph in _paragraphs(section)
    ), (
        "no paragraph under '## Order agreement' holds the phrases of the "
        f"order-showing rule: {ORDER_RULE_PHRASES}"
    )


def test_skill_order_agreement_phase_points_at_the_rule():
    section = _section_body(SKILL_PATH.read_text(encoding="utf-8"), "Order agreement phase")
    assert any(
        "essence of the order" in sentence
        and ("policy.md" in sentence or "Order agreement" in sentence)
        for sentence in _sentences(section)
    ), (
        "no sentence in '### Order agreement phase' holds 'essence of the "
        "order' and names the policy file or its Order agreement section"
    )


def test_both_planner_files_within_configured_ceilings():
    lint = _load_lint_module()
    constants = lint.parse_config_md()
    policy_lines = len(POLICY_PATH.read_text(encoding="utf-8").splitlines())
    skill_lines = len(SKILL_PATH.read_text(encoding="utf-8").splitlines())
    assert policy_lines <= int(constants["policy-md-max-lines"]), (
        f"policy.md has {policy_lines} lines, limit {constants['policy-md-max-lines']}"
    )
    assert skill_lines <= int(constants["skill-md-max-lines"]), (
        f"SKILL.md has {skill_lines} lines, limit {constants['skill-md-max-lines']}"
    )
