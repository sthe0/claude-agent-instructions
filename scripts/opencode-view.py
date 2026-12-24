#!/usr/bin/env python3
"""The instruction view of the OpenCode host: what OpenCode reads, generated from Core's own sources.

    opencode-view.py build [--integration-dir DIR] [--layer-root DIR]...
    opencode-view.py check [--integration-dir DIR] [--layer-root DIR]...
    opencode-view.py manifest [--integration-dir DIR] [--layer-root DIR]...

`build` records its layer roots in `config-dir.layers.json` beside the view (outside it); `check` and
`manifest` without `--layer-root` read them back, so a check compares against the layers the view was built
from. `manifest` prints, as JSON, every source file the view carries (kind, layer index, name, source path and
the view path that carries it): the list a test walks to see that each one reached the model.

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
  skills  `skills/<name>/**` for each directory that holds a `SKILL.md` (at any depth: `skills/specializations/
          <role>` is the skill `specializations/<role>`); a later layer's skill of the same name replaces the
          earlier one whole
  support the other files below `skills/` that sit in no skill directory (`skills/specializations/_shared/*`,
          which each specialist's `SKILL.md` links to), copied with their path; a later layer's file of the same
          path replaces the earlier one
  agents `agents/<name>.md` (not `README.md`), as an OpenCode subagent with the same description and body

Nothing here is tracked in a repository: the view lives only under the integration directory. `check` exits 0
when the directory equals what `build` would write, else 1 and names each missing, extra or changed file.
"""
from __future__ import annotations

import argparse
import json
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
LAYERS_FILE = "config-dir.layers.json"


def _expand(spec: str, base: Path) -> Path:
    home = config_root.agent_home()
    if spec.startswith("~/.claude-agent/"):
        return home / spec[len("~/.claude-agent/"):]
    if spec.startswith("~/"):
        return Path.home() / spec[2:]
    path = Path(spec)
    return path if path.is_absolute() else base / path


def inline_imports(path: Path, depth: int = IMPORT_DEPTH, seen: tuple[Path, ...] = (),
                   found: list[Path] | None = None) -> str:
    """The file's text with each `@path` line replaced by that file's text; a line that names no readable
    file stays as written. `found` collects the files that were inlined."""
    text = path.read_text(encoding="utf-8")
    if depth <= 0:
        return text
    out = []
    for line in text.splitlines():
        match = IMPORT_LINE.match(line)
        target = _expand(match.group(1), path.parent) if match else None
        if target is not None and target.is_file() and target.resolve() not in seen:
            if found is not None:
                found.append(target)
            out.append(inline_imports(target, depth - 1, (*seen, path.resolve()), found).rstrip("\n"))
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def entry_text(layer: Path) -> str:
    parts = []
    for path in (layer / "CLAUDE.md", layer / LAYER_MEMORY_INDEX):
        if path.is_file():
            parts.append(inline_imports(path))
    return "\n".join(parts)


def _walk(root: Path, _seen: set[Path] | None = None):
    """Every path below `root`, including through a symlinked directory: `Path.rglob` does not recurse into
    one before the `recurse_symlinks` keyword (Python 3.13), and a skill or support file reached only via a
    symlink (a shared skill vendored into a layer by link, say) must still reach the view. `_seen` guards a
    symlink cycle by each directory's resolved real path."""
    seen = _seen if _seen is not None else set()
    try:
        resolved = root.resolve()
    except OSError:
        return
    if resolved in seen:
        return
    seen.add(resolved)
    for child in sorted(root.iterdir()):
        yield child
        if child.is_dir():
            yield from _walk(child, seen)


def skill_files(layer: Path) -> dict[str, dict[str, bytes]]:
    """Per skill, the bytes of every regular file below it, keyed by the path in the skill. A skill is a
    directory that holds a `SKILL.md`, at any depth below `skills/` (`skills/specializations/<role>` is one),
    and its name is its path below `skills/`: two layers' skills replace each other only when they are the
    same directory, never because they share a container such as `specializations`."""
    found: dict[str, dict[str, bytes]] = {}
    root = layer / "skills"
    if not root.is_dir():
        return found
    for marker in sorted(p for p in _walk(root) if p.name == "SKILL.md"):
        skill = marker.parent
        if SKIPPED_DIRS & set(skill.relative_to(root).parts):
            continue
        files = {}
        for path in sorted(_walk(skill)):
            relative = path.relative_to(skill)
            if (not path.is_file() or SKIPPED_DIRS & set(relative.parts)
                    or path.name.endswith(SKIPPED_SUFFIXES)):
                continue
            files[relative.as_posix()] = path.read_bytes()
        found[skill.relative_to(root).as_posix()] = files
    return found


def support_files(layer: Path) -> dict[str, bytes]:
    """The bytes of every regular file below `skills/` that sits in no skill directory, keyed by its path below
    `skills/` (`specializations/_shared/marker-protocol.md`, which each specialist's `SKILL.md` links to). The model
    reads them on demand through its file tools, so they carry no marker in the first request; a later layer's file
    of the same path replaces the earlier one."""
    root = layer / "skills"
    if not root.is_dir():
        return {}
    skill_dirs = {p.parent for p in _walk(root) if p.name == "SKILL.md"}
    found = {}
    for path in sorted(_walk(root)):
        relative = path.relative_to(root)
        if (not path.is_file() or SKIPPED_DIRS & set(relative.parts) or path.name.endswith(SKIPPED_SUFFIXES)
                or skill_dirs & set(path.parents)):
            continue
        found[relative.as_posix()] = path.read_bytes()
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
    support: dict[str, bytes] = {}
    agents: dict[str, str] = {}
    entries = []
    for layer in layers:
        entries.append(entry_text(layer))
        skills.update(skill_files(layer))
        support.update(support_files(layer))
        agents.update(agent_files(layer))
    view = {VIEW_ENTRY: "\n".join(part for part in entries if part).encode("utf-8")}
    for name, files in skills.items():
        for relative, data in files.items():
            view[f"skills/{name}/{relative}"] = data
    for relative, data in support.items():
        view[f"skills/{relative}"] = data
    for name, text in agents.items():
        view[f"agents/{name}"] = text.encode("utf-8")
    return view


def manifest(layers: list[Path]) -> list[dict]:
    """Every source file the view carries, one member per file: `kind` (rules, import, memory-index, skill,
    skill-support, agent), `layer` (index into `layers`), `name`, `source`, and `view` (the path in the view that
    carries it, relative to the view directory). A skill, support file or agent a later layer replaces is not a
    member."""
    members: list[dict] = []
    owner: dict[str, int] = {}
    for index, layer in enumerate(layers):
        for name in skill_files(layer):
            owner[f"skills/{name}"] = index
        for name in support_files(layer):
            owner[f"skills/{name}"] = index
        for name in agent_files(layer):
            owner[f"agents/{name}"] = index
    for index, layer in enumerate(layers):
        claude = layer / "CLAUDE.md"
        if claude.is_file():
            imported: list[Path] = []
            inline_imports(claude, found=imported)
            members.append({"kind": "rules", "layer": index, "name": "CLAUDE.md", "source": str(claude),
                            "view": VIEW_ENTRY})
            members += [{"kind": "import", "layer": index, "name": path.name, "source": str(path),
                         "view": VIEW_ENTRY} for path in imported]
        memory = layer / LAYER_MEMORY_INDEX
        if memory.is_file():
            members.append({"kind": "memory-index", "layer": index, "name": memory.name, "source": str(memory),
                            "view": VIEW_ENTRY})
        for name in skill_files(layer):
            if owner[f"skills/{name}"] == index:
                members.append({"kind": "skill", "layer": index, "name": name,
                                "source": str(layer / "skills" / name / "SKILL.md"),
                                "view": f"skills/{name}/SKILL.md"})
        for name in support_files(layer):
            if owner[f"skills/{name}"] == index:
                members.append({"kind": "skill-support", "layer": index, "name": name,
                                "source": str(layer / "skills" / name), "view": f"skills/{name}"})
        for name in agent_files(layer):
            if owner[f"agents/{name}"] == index:
                members.append({"kind": "agent", "layer": index, "name": name, "source": str(layer / "agents" / name),
                                "view": f"agents/{name}"})
    return members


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


def layers_file(integration: Path) -> Path:
    return Path(integration) / LAYERS_FILE


def _layers(extra: list[str]) -> list[Path]:
    return [config_root.agent_home(), *(Path(root) for root in extra)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("command", choices=("build", "check", "manifest"))
    parser.add_argument("--integration-dir", default=None)
    parser.add_argument("--layer-root", action="append", default=[])
    args = parser.parse_args(argv)
    integration = Path(args.integration_dir) if args.integration_dir else oe.integration_dir()
    recorded = layers_file(integration)
    extra = args.layer_root
    if not extra and args.command != "build" and recorded.is_file():
        extra = json.loads(recorded.read_text(encoding="utf-8"))
    directory, layers = view_dir(integration), _layers(extra)
    if args.command == "manifest":
        print(json.dumps(manifest(layers), indent=2))
        return 0
    if args.command == "build":
        count = build(directory, layers)
        recorded.write_text(json.dumps([str(Path(root).resolve()) for root in extra]), encoding="utf-8")
        print(f"view: {count} files in {directory}")
        return 0
    found = problems(directory, layers)
    for line in found[:20]:
        print(line)
    print(f"view: {'current' if not found else f'{len(found)} problem(s)'} ({directory})")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
