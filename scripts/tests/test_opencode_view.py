"""The generated instruction view of the OpenCode host: built from the layers, current, and not tracked.

Each kind of source (rules, memory index, project memory index, skill, agent) in each layer carries its own
marker, so a kind or a layer that did not reach the view is named by the missing marker.
"""
import importlib.util
import json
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
        f"skills/specializations/{name}-role/SKILL.md": f"---\nname: {name}-role\ndescription: ROLE-{name}\n---\n",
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


LAYER_NAMES = ("team", "org", "project")


def test_manifest_names_every_kind_in_every_layer_and_each_is_in_the_view(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    roots = [layer(tmp_path, name) for name in LAYER_NAMES]
    argv = [item for root in roots for item in ("--layer-root", str(root))]
    assert world.install(*argv).returncode == 0
    done = view_cmd(world, "manifest", "--integration-dir", str(world.integration))
    assert done.returncode == 0, done.stderr
    members = json.loads(done.stdout)
    found = {(m["layer"], m["kind"], m["name"]) for m in members}
    for index, name in enumerate(LAYER_NAMES, start=1):
        for kind, member in (("rules", "CLAUDE.md"), ("memory-index", "MEMORY.md"), ("skill", f"{name}-skill"),
                             ("skill", f"specializations/{name}-role"), ("agent", f"{name}-agent.md")):
            assert (index, kind, member) in found, (index, kind, member)
    assert not any(m["name"] == "README.md" for m in members)
    view = world.integration / "config-dir"
    for member in members:
        assert (view / member["view"]).is_file(), member


def test_layers_sharing_a_container_directory_keep_each_others_skills(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    (world.agent_home / "skills" / "specializations" / "dev").mkdir(parents=True)
    (world.agent_home / "skills" / "specializations" / "dev" / "SKILL.md").write_text("CORE-DEV\n", encoding="utf-8")
    team = layer(tmp_path, "team")
    assert world.install("--layer-root", str(team)).returncode == 0
    skills = world.integration / "config-dir" / "skills" / "specializations"
    assert (skills / "dev" / "SKILL.md").read_text(encoding="utf-8") == "CORE-DEV\n"
    assert (skills / "team-role" / "SKILL.md").is_file()


def test_files_below_skills_outside_any_skill_directory_are_in_the_view_with_their_path(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    shared = world.agent_home / "skills" / "specializations" / "_shared"
    shared.mkdir(parents=True)
    (shared / "marker-protocol.md").write_text("CORE-PROTOCOL\n", encoding="utf-8")
    (shared / "__pycache__").mkdir()
    (shared / "__pycache__" / "x.pyc").write_bytes(b"\0")
    team = layer(tmp_path, "team")
    (team / "skills" / "specializations" / "_shared").mkdir(parents=True)
    (team / "skills" / "specializations" / "_shared" / "marker-protocol.md").write_text("TEAM-PROTOCOL\n", encoding="utf-8")
    (team / "skills" / "specializations" / "_shared" / "extra.md").write_text("TEAM-EXTRA\n", encoding="utf-8")
    assert world.install("--layer-root", str(team)).returncode == 0
    skills = world.integration / "config-dir" / "skills" / "specializations" / "_shared"
    assert (skills / "marker-protocol.md").read_text(encoding="utf-8") == "TEAM-PROTOCOL\n"
    assert (skills / "extra.md").read_text(encoding="utf-8") == "TEAM-EXTRA\n"
    assert not (skills / "__pycache__").exists()
    members = json.loads(view_cmd(world, "manifest", "--integration-dir", str(world.integration)).stdout)
    support = {(m["layer"], m["name"]) for m in members if m["kind"] == "skill-support"}
    assert support == {(1, "specializations/_shared/marker-protocol.md"), (1, "specializations/_shared/extra.md")}
    assert view_cmd(world, "check", "--integration-dir", str(world.integration)).returncode == 0


def test_manifest_leaves_out_a_skill_a_later_layer_replaces(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    shadow = tmp_path / "shadow"
    (shadow / "skills" / "world-skill").mkdir(parents=True)
    (shadow / "skills" / "world-skill" / "SKILL.md").write_text("SHADOWED\n", encoding="utf-8")
    assert world.install("--layer-root", str(shadow)).returncode == 0
    members = json.loads(view_cmd(world, "manifest", "--integration-dir", str(world.integration)).stdout)
    owners = [m["layer"] for m in members if m["name"] == "world-skill"]
    assert owners == [1]


def test_check_reads_the_layers_the_view_was_built_from(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    team = layer(tmp_path, "team")
    assert world.install("--layer-root", str(team)).returncode == 0
    checked = view_cmd(world, "check", "--integration-dir", str(world.integration))
    assert checked.returncode == 0, checked.stdout
    (team / "CLAUDE.md").write_text("RULES-team-changed\n", encoding="utf-8")
    stale = view_cmd(world, "check", "--integration-dir", str(world.integration))
    assert stale.returncode == 1 and "changed: AGENTS.md" in stale.stdout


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


def test_skill_files_finds_a_skill_reached_only_through_a_symlink(tmp_path):
    spec = importlib.util.spec_from_file_location("opencode_view", ow.VIEW)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "layer"
    outside = tmp_path / "outside-skill"
    (outside).mkdir(parents=True)
    (outside / "SKILL.md").write_text("SKILL-LINKED\n", encoding="utf-8")
    (root / "skills").mkdir(parents=True)
    (root / "skills" / "linked-skill").symlink_to(outside, target_is_directory=True)
    found = module.skill_files(root)
    assert found["linked-skill"]["SKILL.md"] == b"SKILL-LINKED\n"


def test_view_includes_skills_behind_directory_symlinks(tmp_path):
    """E9: a skill reached only through a symlinked directory (a shared skill vendored into a layer by link)
    reaches the built view and the manifest, not only `skill_files`'s own return value."""
    world = ow.LaunchWorld(tmp_path)
    team = layer(tmp_path, "team")
    outside = tmp_path / "outside-skill"
    outside.mkdir(parents=True)
    (outside / "SKILL.md").write_text("SKILL-LINKED\n", encoding="utf-8")
    (outside / "refs").mkdir()
    (outside / "refs" / "more.md").write_text("LINKED-REF\n", encoding="utf-8")
    (team / "skills" / "linked-skill").symlink_to(outside, target_is_directory=True)
    assert world.install("--layer-root", str(team)).returncode == 0
    view = world.integration / "config-dir"
    assert (view / "skills" / "linked-skill" / "SKILL.md").read_text(encoding="utf-8") == "SKILL-LINKED\n"
    assert (view / "skills" / "linked-skill" / "refs" / "more.md").read_text(encoding="utf-8") == "LINKED-REF\n"
    members = json.loads(view_cmd(world, "manifest", "--integration-dir", str(world.integration)).stdout)
    assert any(m["kind"] == "skill" and m["name"] == "linked-skill" for m in members)
    assert view_cmd(world, "check", "--integration-dir", str(world.integration)).returncode == 0


def test_view_survives_symlink_cycle(tmp_path):
    """E9: a symlink cycle below `skills/` does not hang the build and does not duplicate the skill it loops
    through — the `_walk` cycle guard (resolved real path) is exercised at the view-build level."""
    spec = importlib.util.spec_from_file_location("opencode_view", ow.VIEW)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "layer"
    (root / "skills" / "cyclic-skill").mkdir(parents=True)
    (root / "skills" / "cyclic-skill" / "SKILL.md").write_text("SKILL-CYCLIC\n", encoding="utf-8")
    (root / "skills" / "cyclic-skill" / "loop").symlink_to(root / "skills", target_is_directory=True)
    found = module.skill_files(root)
    assert found.keys() == {"cyclic-skill"}
    assert found["cyclic-skill"]["SKILL.md"] == b"SKILL-CYCLIC\n"

    world = ow.LaunchWorld(tmp_path)
    team = layer(tmp_path, "team-cycle")
    (team / "skills" / "cyclic-skill").mkdir(parents=True)
    (team / "skills" / "cyclic-skill" / "SKILL.md").write_text("SKILL-CYCLIC\n", encoding="utf-8")
    (team / "skills" / "cyclic-skill" / "loop").symlink_to(team / "skills", target_is_directory=True)
    done = world.install("--layer-root", str(team))
    assert done.returncode == 0, done.stderr
    members = json.loads(view_cmd(world, "manifest", "--integration-dir", str(world.integration)).stdout)
    cyclic = [m for m in members if m["name"] == "cyclic-skill"]
    assert len(cyclic) == 1
