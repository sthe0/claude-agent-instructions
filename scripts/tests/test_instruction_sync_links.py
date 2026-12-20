"""Exercise the link checks with a private install, including the Cursor boundary."""
import os
import subprocess
import sys
from pathlib import Path


SYNC = Path(__file__).resolve().parents[1] / "verify-instructions-sync.sh"


def _install(home):
    repo, agent = home / "repo with spaces", home / ".claude-agent"
    bindir = home / "bin"
    bindir.mkdir()
    # Keep git fetch local and count interpreter launches, regardless of link count.
    for name, script in {
        "git": 'if [ "$1" = rev-list ]; then echo 0; fi',
        "python3": 'echo launch >> "$HOME/launches"\nexec "$PYTHON" "$@"',
    }.items():
        path = bindir / name
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o755)
    env = dict(os.environ, HOME=str(home), CLAUDE_AGENT_HOME=str(agent), CLAUDE_INSTRUCTIONS_REPO=str(repo),
               PATH=str(bindir) + os.pathsep + os.environ["PATH"], PYTHON=sys.executable)

    def link(dst, src, directory=False):
        src.parent.mkdir(parents=True, exist_ok=True)
        if directory:
            src.mkdir()
        else:
            src.touch()
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.symlink_to(os.path.relpath(src, dst.parent))
        return dst

    links = [
        link(agent / "CLAUDE.md", repo / "CLAUDE.md"),
        link(home / ".cursor/rules/claude-code-sync.mdc", repo / "cursor/rules/claude-code-sync.mdc"),
        link(agent / "memory-global", repo / "memory-global", True),
    ]
    return repo, agent, links, link, env


def test_empty_skill_groups_need_only_one_link_check(tmp_path):
    _, _, links, _, env = _install(tmp_path)
    result = subprocess.run(["bash", str(SYNC)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines()[1:4] == [f"OK: {link}" for link in links]
    assert (tmp_path / "launches").read_text().splitlines() == ["launch"]


def test_link_batches_preserve_names_and_report_all_failures_in_order(tmp_path):
    repo, agent, links, link, env = _install(tmp_path)
    for name in ("two words.md", "quoted ' $ [a].md", "a\nline.md"):
        links.append(link(agent / "agents" / name, repo / "agents" / name))
    skill = link(agent / "skills/main", repo / "skills/main", True)
    special = link(agent / "skills/child", repo / "skills/specializations/child", True)
    doctor = repo / "cursor/scripts/cursor-doctor.sh"
    doctor.parent.mkdir(parents=True)
    doctor.write_text("#!/bin/sh\necho doctor-marker\n")
    doctor.chmod(0o755)

    result = subprocess.run(["bash", str(SYNC)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert all(f"OK: {path}\n" in result.stdout for path in [*links, skill, special])
    assert (tmp_path / "launches").read_text().splitlines() == ["launch"] * 3

    links[0].unlink()
    links[1].unlink()
    links[1].touch()
    skill.unlink()
    skill.symlink_to("main")  # cycle
    special.unlink()
    special.symlink_to("missing")
    result = subprocess.run(["bash", str(SYNC)], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1
    markers = [f"FAIL: not a symlink: {path}" for path in links[:2]]
    markers += [f"OK: {links[2]}", f"FAIL: {skill} ->", "doctor-marker", f"FAIL: {special} ->", "Some checks failed."]
    positions = [result.stdout.index(marker) for marker in markers]
    assert positions == sorted(positions) and result.stdout.count("FAIL:") == 4
