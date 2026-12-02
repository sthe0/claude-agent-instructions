#!/usr/bin/env python3
"""The instruction view of the OpenCode host: what OpenCode reads, generated from Core's own sources.

    opencode-view.py build [--integration-dir DIR] [--layer-root DIR]...
    opencode-view.py check [--integration-dir DIR] [--layer-root DIR]...

Difficulty removed: Claude Code reads `CLAUDE.md` with its `@` imports, skills and agents from the agent
home; OpenCode reads its own entry file (`AGENTS.md`), `skills/` and `agents/` from the config directory it is
started with. Keeping a second hand-written copy would drift, so the copy is generated and never edited.

The view is the directory `config-dir` of the integration directory (the one the launch command points
`OPENCODE_CONFIG_DIR` at; probe P3 observed an `AGENTS.md`, skills and agents there reach the model, and an
`AGENTS.md` in the global config directory, `~/.claude/CLAUDE.md` and the agent home's `CLAUDE.md` do not). It is
built from the layer roots in order, the agent home (Core as deployed, with the personal layer on it) first and
each `--layer-root` after it (a team, org or project root: its `CLAUDE.md`, `skills/`, `agents/`,
`agent-memory/MEMORY.md`). Per artifact kind and layer:

  entry   `CLAUDE.md` of each layer, its `@path` import lines replaced by the file they name (the constants and
          the global memory index come in this way), then `agent-memory/MEMORY.md`, all joined into `AGENTS.md`
  skills  `skills/<name>/**`; a later layer's skill of the same name replaces the earlier one whole
  agents  `agents/<name>.md` (not `README.md`), as an OpenCode subagent with the same description and body

Nothing here is tracked in a repository: the view lives only under the integration directory. `check` exits 0
when the directory equals what `build` would write, else 1 and names each missing, extra or changed file.
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import config_root  # noqa: E402
from lib import opencode_events as oe  # noqa: E402
from lib.opencode_launch import VIEW_ENTRY, view_dir  # noqa: E402

IMPORT_DEPTH = 4
IMPORT_LINE = re.compile(r"^@(\S+)[ \t]*$")
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.S)
SKIPPED_DIRS = frozenset({"__pycache__"})
SKIPPED_SUFFIXES = (".pyc",)
AGENT_README = "README.md"
LAYER_MEMORY_INDEX = Path("agent-memory") / "MEMORY.md"


def _expand(spec: str, base: Path) -> Path:
    home = config_root.agent_home()
    if spec.startswith("~/.claude-agent/"):
        return home / spec[len("~/.claude-agent/"):]
    if spec.startswith("~/"):
        return Path.home() / spec[2:]
    path = Path(spec)
    return path if path.is_absolute() else base / path


def inline_imports(path: Path, depth: int = IMPORT_DEPTH, seen: tuple[Path, ...] = ()) -> str:
    """The file's text with each `@path` line replaced by that file's text; a line that names no readable
    file stays as written."""
    text = path.read_text(encoding="utf-8")
    if depth <= 0:
        return text
    out = []
    for line in text.splitlines():
        match = IMPORT_LINE.match(line)
        target = _expand(match.group(1), path.parent) if match else None
        if target is not None and target.is_file() and target.resolve() not in seen:
            out.append(inline_imports(target, depth - 1, (*seen, path.resolve())).rstrip("\n"))
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def entry_text(layer: Path) -> str:
    parts = []
    for path in (layer / "CLAUDE.md", layer / LAYER_MEMORY_INDEX):
        if path.is_file():
            parts.append(inline_imports(path))
    return "\n".join(parts)


def skill_files(layer: Path) -> dict[str, dict[str, bytes]]:
    """Per skill directory name, the bytes of every regular file below it, keyed by the path in the skill."""
    found: dict[str, dict[str, bytes]] = {}
    root = layer / "skills"
    if not root.is_dir():
        return found
    for skill in sorted(root.iterdir()):
        if not skill.is_dir() or skill.name in SKIPPED_DIRS:
            continue
        files = {}
        for path in sorted(skill.rglob("*")):
            relative = path.relative_to(skill)
            if (not path.is_file() or SKIPPED_DIRS & set(relative.parts)
                    or path.name.endswith(SKIPPED_SUFFIXES)):
                continue
            files[relative.as_posix()] = path.read_bytes()
        found[skill.name] = files
    return found


def subagent_text(source: str) -> str:
    """An OpenCode subagent file from a Claude agent file: the description and the body, mode subagent."""
    match = FRONTMATTER.match(source)
    head, body = (match.group(1), match.group(2)) if match else ("", source)
    description = next((line.split(":", 1)[1].strip() for line in head.splitlines()
                        if line.startswith("description:")), "")
    return f"---\ndescription: {description}\nmode: subagent\n---\n{body}"


def agent_files(layer: Path) -> dict[str, str]:
    root = layer / "agents"
    if not root.is_dir():
        return {}
    return {path.name: subagent_text(path.read_text(encoding="utf-8")) for path in sorted(root.glob("*.md"))
            if path.name != AGENT_README}


def render(layers: list[Path]) -> dict[str, bytes]:
    """The whole view as relative path -> bytes."""
    skills: dict[str, dict[str, bytes]] = {}
    agents: dict[str, str] = {}
    entries = []
    for layer in layers:
        entries.append(entry_text(layer))
        skills.update(skill_files(layer))
        agents.update(agent_files(layer))
    view = {VIEW_ENTRY: "\n".join(part for part in entries if part).encode("utf-8")}
    for name, files in skills.items():
        for relative, data in files.items():
            view[f"skills/{name}/{relative}"] = data
    for name, text in agents.items():
        view[f"agents/{name}"] = text.encode("utf-8")
    return view


def actual(directory: Path) -> dict[str, bytes]:
    if not directory.is_dir():
        return {}
    return {path.relative_to(directory).as_posix(): path.read_bytes()
            for path in sorted(directory.rglob("*")) if path.is_file()}


def build(directory: Path, layers: list[Path]) -> int:
    """Write the view; returns the number of files."""
    if directory.name != "config-dir":
        raise ValueError(f"{directory} is not a view directory (a `config-dir` of an integration directory)")
    view = render(layers)
    if directory.exists():
        shutil.rmtree(directory)
    for relative, data in view.items():
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return len(view)


def problems(directory: Path, layers: list[Path]) -> list[str]:
    expected, found = render(layers), actual(directory)
    out = [f"missing: {name}" for name in sorted(expected.keys() - found.keys())]
    out += [f"extra: {name}" for name in sorted(found.keys() - expected.keys())]
    out += [f"changed: {name}" for name in sorted(expected.keys() & found.keys()) if expected[name] != found[name]]
    return out


def _layers(extra: list[str]) -> list[Path]:
    return [config_root.agent_home(), *(Path(root) for root in extra)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=("build", "check"))
    parser.add_argument("--integration-dir", default=None)
    parser.add_argument("--layer-root", action="append", default=[])
    args = parser.parse_args(argv)
    integration = Path(args.integration_dir) if args.integration_dir else oe.integration_dir()
    directory, layers = view_dir(integration), _layers(args.layer_root)
    if args.command == "build":
        print(f"view: {build(directory, layers)} files in {directory}")
        return 0
    found = problems(directory, layers)
    for line in found[:20]:
        print(line)
    print(f"view: {'current' if not found else f'{len(found)} problem(s)'} ({directory})")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
