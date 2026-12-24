"""The entry points stay small, with their full, reachable operating instructions."""
import re
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[2] / "skills"
PLANNER = SKILLS / "specializations/planner"
DIFFICULTY = SKILLS / "overcome-difficulty"


@pytest.mark.parametrize("folder", [PLANNER, DIFFICULTY])
def test_load_only_the_entry_and_link_all_sibling_instructions(folder):
    entry = folder / "SKILL.md"
    text = entry.read_text()
    assert entry.stat().st_size < 8192
    assert text.startswith(f"---\nname: {folder.name}\n")
    links = set(re.findall(r"\]\(([\w.-]+\.md)(?:#[^)]*)?\)", text))
    assert links == {p.name for p in folder.glob("*.md") if p != entry}
    for name in links:
        section = (folder / name).read_text()
        assert section.strip() and section.count("```") % 2 == 0
        assert section.strip() not in text


def test_planner_keeps_the_return_contract_and_can_reach_approval_rules():
    entry = (PLANNER / "SKILL.md").read_text()
    assert "PLAN-READY:\nPlan: /absolute/path/to/plan.toml\nSummary:" in entry
    assert (PLANNER / "../_shared/marker-protocol.md").is_file()
    assert "plan-review-walk" in (PLANNER / "review.md").read_text()
    assert "--presentation-id" in (PLANNER / "presentation.md").read_text()
    assert "negative_control" in (PLANNER / "policy.md").read_text()


def test_difficulty_keeps_diagnosis_recovery_and_depth_contracts():
    entry = (DIFFICULTY / "SKILL.md").read_text()
    for phase in ("declare", "investigate", "critique", "normalize"):
        assert f"agentctl {phase}" in entry
        assert f"agentctl {phase}" in (DIFFICULTY / f"{phase}.md").read_text()
    assert "--plan-digest" in (DIFFICULTY / "handoff.md").read_text()
    for marker in ("LOOP_DETECTED:", "spawn-cursor-escape.py"):
        assert marker in entry and marker in (DIFFICULTY / "escape.md").read_text()
