"""The generated instruction view of the OpenCode host: built from the layers, current, and not tracked.

Each kind of source (rules, memory index, project memory index, skill, agent) in each layer carries its own
marker, so a kind or a layer that did not reach the view is named by the missing marker.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

import opencode_launch_world as ow


def layer(root: Path, name: str) -> Path:
    base = root / name
    for rel, text in {
        "CLAUDE.md": f"RULES-{name}\n",
        "agent-memory/MEMORY.md": f"PROJECT-MEMORY-{name}\n",
        f"skills/{name}-skill/SKILL.md": f"SKILL-{name}\n",
        f"skills/{name}-skill/refs/more.md": f"SKILL-REF-{name}\n",
        f"agents/{name}-agent.md": f"---\nname: {name}-agent\ndescription: AGENT-{name}\n---\nbody-{name}\n",
        "agents/README.md": "not an agent\n",
    }.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return base


def view_cmd(world, *argv):
    return world.run([sys.executable, str(ow.VIEW), *argv])


def test_installer_builds_view(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    team = layer(tmp_path, "team")
    done = world.install("--layer-root", str(team))
    assert done.returncode == 0, done.stderr
    view = world.integration / "config-dir"
    entry = (view / "AGENTS.md").read_text(encoding="utf-8")
    assert ow.MARKERS["rules"] in entry and ow.MARKERS["memory-index"] in entry
    assert ow.MARKERS["project-memory"] in entry
    assert "RULES-team" in entry and "PROJECT-MEMORY-team" in entry
    assert ow.MARKERS["skill"] in (view / "skills" / "world-skill" / "SKILL.md").read_text(encoding="utf-8")
    assert (view / "skills" / "team-skill" / "refs" / "more.md").read_text(encoding="utf-8") == "SKILL-REF-team\n"
    agent = (view / "agents" / "world-agent.md").read_text(encoding="utf-8")
    assert "mode: subagent" in agent and ow.MARKERS["agent"] in agent
    assert "AGENT-team" in (view / "agents" / "team-agent.md").read_text(encoding="utf-8")
    assert not (view / "agents" / "README.md").exists()
    assert "~/.claude-agent" not in entry


def test_view_current_no_extra_files(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    assert world.install().returncode == 0
    checked = view_cmd(world, "check", "--integration-dir", str(world.integration))
    assert checked.returncode == 0, checked.stdout
    assert "current" in checked.stdout
    (world.integration / "config-dir" / "stray.md").write_text("x\n", encoding="utf-8")
    stale = view_cmd(world, "check", "--integration-dir", str(world.integration))
    assert stale.returncode == 1 and "extra: stray.md" in stale.stdout


def test_view_check_reports_a_changed_source(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    assert world.install().returncode == 0
    (world.agent_home / "CLAUDE.md").write_text("changed\n", encoding="utf-8")
    stale = view_cmd(world, "check", "--integration-dir", str(world.integration))
    assert stale.returncode == 1 and "changed: AGENTS.md" in stale.stdout


def test_later_layer_skill_replaces_the_earlier_whole(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    shadow = tmp_path / "shadow"
    (shadow / "skills" / "world-skill").mkdir(parents=True)
    (shadow / "skills" / "world-skill" / "SKILL.md").write_text("SHADOWED\n", encoding="utf-8")
    assert world.install("--layer-root", str(shadow)).returncode == 0
    skill = world.integration / "config-dir" / "skills" / "world-skill"
    assert (skill / "SKILL.md").read_text(encoding="utf-8") == "SHADOWED\n"


def test_build_refuses_a_directory_that_is_not_a_view(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep\n", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("opencode_view", ow.VIEW)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(ValueError):
        module.build(victim, [world.agent_home])
    assert (victim / "keep.txt").is_file()
