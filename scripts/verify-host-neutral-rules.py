"""Check that the hook rules hold no name that belongs to one host.

Examines every module of lib/rules and every repository module they import at any
depth, on the syntax tree, and prints one hit per line, its class first:

  stdin          a read of standard input
  payload-field  a field of Claude Code's hook payload or the name of one of its events,
                 as an identifier or in a text
  log-entry      an entry of Claude Code's session log, or a field only such an entry has
  tool-name      a Claude Code tool name as a whole word in a text

Docstrings and comments are not examined. Only `import` statements are followed, so
a module loaded by file path is not seen. The keys a log entry shares with any record
(name, input, content, type) are not matched: code reaches them only through an entry
it picked by one of the listed words. The word lists are a selection, not every name
the host has. Left out on purpose: the payload words the engine uses for its own
things (file_path, command, cwd, session_id, permission_mode) and the event name Stop.
Not seen either: standard input read through a renamed `sys` or by descriptor with
os.read.

TABLE excuses the hits that no host event passes through, PROSE a sentence in which a
tool's name is an ordinary English word; an entry that matches nothing is an error.

--require-every-field-read also reports, as `unread-field`, each field of a dataclass
in the examined event.py that no other examined module given or in the package loads
as an attribute: a neutral form holds nothing a rule does not use. Only top-level
dataclasses are seen. A hook file is not in the package, so its reads do not count.
The match is by the field's name alone, so a read of the same name on any other
object satisfies it.

Exit 0 clean, 1 a hit, an unread field or an outdated entry, 2 could not check.
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
PACKAGE = SCRIPTS / "lib" / "rules"

PAYLOAD_FIELDS = (
    "tool_name", "tool_input", "tool_response", "transcript_path", "hook_event_name",
    "stop_hook_active", "hookSpecificOutput", "permissionDecision", "permissionDecisionReason",
    "notebook_path", "PreToolUse", "PostToolUse", "UserPromptSubmit", "SessionStart",
    "SubagentStop", "SubagentStart", "SessionEnd", "PermissionRequest", "PreCompact",
    "Notification", "hookEventName", "additionalContext", "systemMessage",
)
STDIN_FILES = ("/dev/stdin", "/dev/fd/0", "/proc/self/fd/0")
LOG_ENTRY_NAMES = (
    "tool_use", "tool_result", "tool_use_id", "toolUseResult", "is_error", "isMeta",
    "isSidechain", "queued_command", "subagent_type",
)
TOOL_NAMES = (
    "Agent", "AskUserQuestion", "Bash", "CronCreate", "Edit", "EnterPlanMode", "ExitPlanMode",
    "Glob", "Grep", "Monitor", "MultiEdit", "NotebookEdit", "Read", "ScheduleWakeup",
    "SendMessage", "Skill", "Task", "TaskCreate", "TaskOutput", "TaskStop", "TaskUpdate",
    "TodoWrite", "ToolSearch", "WebFetch", "WebSearch", "Workflow", "Write",
)


def _excused(module: str, reason: str, *names: str) -> dict[tuple[str, str], str]:
    return {(module, name): reason for name in names}


# (module relative to scripts/, name) -> why no host event passes through the hit
TABLE: dict[tuple[str, str], str] = {
    **_excused("agentctl/advisor.py",
               "text of the prompts of judges that only hooks call; the prompts "
               "a rule sends name no tool",
               "AskUserQuestion", "Write"),
    **_excused("agentctl/gates.py",
               "blocker texts of engine verbs; the only call from a rule is "
               "difficulty_blockers, which names no tool",
               "AskUserQuestion", "Bash"),
    **_excused("agentctl/gates.py",
               "asks whether the answer hook is wired, for an engine verb",
               "PostToolUse"),
    **_excused("agentctl/grants.py",
               "permission rules the engine writes for a spawned child and checks a "
               "recorded denial against; a rule reaches only the loading of stored "
               "grants, which names no tool",
               "Bash", "Edit", "NotebookEdit", "Read", "Write", "tool_input", "tool_name"),
    **_excused("agentctl/plan_resources.py",
               "resolves the permission rules a plan declares, when it is submitted",
               "Bash", "Edit", "NotebookEdit", "Read", "Write"),
    **_excused("agentctl/render.py",
               "plan and brief text the engine prints; a rule renders nothing",
               "Read", "Task"),
    **_excused("agentctl/runtime_host.py",
               "asks whether an answer hook is wired, for an engine verb; a rule "
               "does not ask",
               "tool_name"),
    **_excused("agentctl/state.py",
               "commit trailer names written by engine verbs, not tools",
               "Agent", "Task"),
    **_excused("agentctl/state.py",
               "the engine's own record of a permission a child asked for",
               "PermissionRequest"),
    **_excused("lib/argv_text.py",
               "the English verb in an engine message",
               "Write"),
    **_excused("lib/hook_parity.py",
               "the table of wired hooks and the OpenCode mechanism that carries each",
               "PermissionRequest", "PostToolUse", "PreToolUse", "SessionEnd", "SessionStart",
               "SubagentStop", "UserPromptSubmit"),
    **_excused("lib/hook_wiring.py",
               "the table of hooks each settings file registers, probed by engine verbs",
               "Agent", "AskUserQuestion", "Bash", "Edit", "PreToolUse", "Task",
               "UserPromptSubmit", "Write"),
    **_excused("lib/host_llm.py",
               "names the hook each model call site belongs to, for the call-site registry",
               "PreToolUse"),
    **_excused("lib/kind_baselines.py",
               "permission rules of each specialist kind, read when one is spawned",
               "Bash", "Grep", "Read", "Write"),
    **_excused("lib/opencode_events.py",
               "the OpenCode bridge's translation into Claude Code events; it runs "
               "before a hook file, and no rule calls it",
               "Agent", "AskUserQuestion", "Bash", "Edit", "Glob", "Grep", "PostToolUse",
               "PreToolUse", "Read", "SessionEnd", "SessionStart", "Skill", "UserPromptSubmit",
               "WebFetch", "WebSearch", "Write", "additionalContext", "hookSpecificOutput",
               "hook_event_name", "isMeta", "permissionDecision", "permissionDecisionReason",
               "queued_command", "stop_hook_active", "subagent_type", "systemMessage",
               "tool_input", "tool_name",
               "tool_response", "tool_result", "tool_use", "tool_use_id", "transcript_path"),
}

# module -> the sentence of its text in which a tool's name is an ordinary English word
PROSE = {"lib/rules/canon_guard.py": "Write the absolute path out literally"}

_CLASS_OF = {
    name: cls
    for cls, names in (("payload-field", PAYLOAD_FIELDS), ("log-entry", LOG_ENTRY_NAMES),
                       ("tool-name", TOOL_NAMES))
    for name in names
}
_WORD = re.compile(r"(?<!\w)(?:%s)(?!\w)" % "|".join(sorted(_CLASS_OF, key=len, reverse=True)))


def _identifier(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, (ast.arg, ast.keyword)):
        return node.arg
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    return None


def _reads_stdin(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in ("stdin", "__stdin__") and isinstance(node.value, ast.Name) and node.value.id == "sys"
    if isinstance(node, ast.ImportFrom):
        return node.module == "sys" and any(alias.name in ("stdin", "__stdin__") for alias in node.names)
    if isinstance(node, ast.Import):
        return any(alias.name == "fileinput" for alias in node.names)
    if isinstance(node, ast.Constant):
        return node.value in STDIN_FILES
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id == "input":
            return True
        first = node.args[0] if node.args else None
        return node.func.id == "open" and isinstance(first, ast.Constant) and first.value == 0
    return False


def _docstrings(tree: ast.Module) -> set[ast.AST]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(first.value)
    return found


def _hits(tree: ast.Module, prose: str):
    """(line, class, name) for every hit in one module; `prose` is its PROSE sentence or ""."""
    docstrings = _docstrings(tree)
    prose_found = not prose
    for node in ast.walk(tree):
        if _reads_stdin(node):
            yield node.lineno, "stdin", "stdin"
        identifier = _identifier(node)
        if identifier in _CLASS_OF and _CLASS_OF[identifier] != "tool-name":
            yield node.lineno, _CLASS_OF[identifier], identifier
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in docstrings:
            prose_found = prose_found or prose in node.value
            for name in _WORD.findall(node.value.replace(prose, "") if prose else node.value):
                yield node.lineno, _CLASS_OF[name], name
    if not prose_found:
        yield 1, "stale-entry", prose


def _import_root(path: Path) -> Path:
    directory = path.parent
    while (directory / "__init__.py").is_file():
        directory = directory.parent
    return directory


def _module_file(base: Path, parts: list[str]) -> Path | None:
    target = base.joinpath(*parts)
    for candidate in (target.parent / f"{target.name}.py", target / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _imported_files(tree: ast.Module, path: Path, root: Path):
    """The repository files `tree` imports; anything that resolves to no file under
    `root` is the standard library or an installed package."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets = [(root, alias.name.split(".")) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = path.parents[node.level - 1] if node.level else root
            module = node.module.split(".") if node.module else []
            targets = [(base, module + [alias.name]) for alias in node.names]
        else:
            continue
        for base, parts in targets:
            for end in range(1, len(parts) + 1):
                found = _module_file(base, parts[:end])
                if found is not None:
                    yield found


def examine(entries: list[Path]) -> list[tuple[str, int, str, str]]:
    """(module, line, class, name) over `entries` and all they import."""
    queue = [(path, _import_root(path)) for path in entries]
    seen: set[Path] = set()
    found = []
    while queue:
        path, root = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        module = path.relative_to(root).as_posix()
        found.extend((module, *hit) for hit in _hits(tree, PROSE.get(module, "")))
        queue.extend((imported, root) for imported in _imported_files(tree, path, root))
    return sorted(set(found))


def _dataclass_fields(tree: ast.Module):
    """(line, class, field) of every field of every dataclass of a module."""
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        decorators = (d.func if isinstance(d, ast.Call) else d for d in node.decorator_list)
        if any(_identifier(d) == "dataclass" for d in decorators):
            for item in node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    yield item.lineno, node.name, item.target.id


def _attributes_read(tree: ast.Module):
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            yield node.attr
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
              and len(node.args) > 1 and isinstance(node.args[1], ast.Constant)):
            yield node.args[1].value


def unread_fields(entries: list[Path]) -> list[str] | None:
    """One failure line per field of an event.py among `entries` that no other entry
    reads, or None when there is no such field to look for."""
    trees = {path: ast.parse(path.read_text(encoding="utf-8"), filename=str(path)) for path in entries}
    forms = {path: tree for path, tree in trees.items() if path.name == "event.py"}
    fields = [(path, *field) for path, tree in forms.items() for field in _dataclass_fields(tree)]
    if not fields:
        return None
    read = {name for path, tree in trees.items() if path not in forms for name in _attributes_read(tree)}
    return [f"unread-field {path.relative_to(_import_root(path)).as_posix()}:{line} {cls}.{name}"
            for path, line, cls, name in fields if name not in read]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--modules", nargs="+", type=Path,
                        help="examine these files instead of the package")
    parser.add_argument("--require-every-field-read", action="store_true",
                        help="report a field of event.py's dataclasses that no rule reads")
    args = parser.parse_args(argv)
    given = [path.resolve() for path in args.modules or []]
    entries = given or sorted(PACKAGE.glob("*.py"))
    if not entries:
        print(f"could not check: no module in {PACKAGE}", file=sys.stderr)
        return 2
    try:
        hits = examine(entries)
        unread = unread_fields(entries) if args.require_every_field_read else []
    except (OSError, SyntaxError, ValueError) as exc:
        print(f"could not check: {exc}", file=sys.stderr)
        return 2
    if unread is None:
        print("could not check: no event.py with a dataclass field among the modules", file=sys.stderr)
        return 2

    failures = [f"{cls} {module}:{line} {name}"
                for module, line, cls, name in hits if (module, name) not in TABLE]
    due = set(TABLE)
    if given:
        modules = {path.relative_to(_import_root(path)).as_posix() for path in given}
        due = {key for key in due if key[0] in modules}
    stale = due - {(module, name) for module, _line, _cls, name in hits}
    failures += [f"stale-entry {module} {name}" for module, name in sorted(stale)]
    failures += unread

    for failure in failures:
        print(failure)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
