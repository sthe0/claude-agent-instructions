#!/usr/bin/env python3
"""Check current memory guidance and flag advice affected by implementation changes.

Only structured pointers, declared paths and explicit CLI snippets are contracts.
Dated examples may mention removed commands. Changed dependencies nominate a human
review and never imply that the advice is invalid. No documented command is run.
"""
from __future__ import annotations

import argparse
import functools
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import sys

from lib import leaf_forms as forms
from lib import principle_provenance as pp

ROOT = Path(__file__).resolve().parents[1]
MEMORY = Path("memory-global")
CURRENT = re.compile(r"^## Current guidance[ \t]*\n(.*?)(?=^## |\Z)", re.M | re.S)
CODE = re.compile(r"`([^`\n]+)`")
POINTER = re.compile(
    r"^- \[([^\n]+?)\]\(([^)#\n]+\.md)\)(?: — (.*?))?(?: ← .*)?$", re.M
)
# Membership controls which local argument parsers may be loaded. These names
# never form a command line and the example arguments are never executed.
PARSER_NAMES = frozenset({"agentctl", "record-experience.py", "spawn-specialist.py"})
MENTION = re.compile(r"(?<![\w.-])(?:scripts/)?(?:[\w.-]+/)*[\w.-]+\.(?:py|sh)\b")


def git_paths(*args: str) -> set[str]:
    data = subprocess.check_output(["git", "-C", str(ROOT), *args, "-z"])
    return {p.decode("utf-8", "surrogateescape") for p in data.split(b"\0") if p}


def snapshot(staged: bool) -> tuple[dict[Path, str], set[str] | None]:
    """Ordinary staged files need no subprocess. Recover partial hunks from the index."""
    if not staged:
        return ({p.relative_to(ROOT): p.read_text(encoding="utf-8")
                 for p in (ROOT / MEMORY).rglob("*.md") if p.is_file()}, None)
    tracked = git_paths("ls-files")
    dirty = git_paths("diff", "--name-only")
    docs = {}
    for rel in sorted(tracked):
        if not (rel.startswith("memory-global/") and rel.endswith(".md")):
            continue
        if rel in dirty:
            docs[Path(rel)] = subprocess.check_output(
                ["git", "-C", str(ROOT), "show", ":" + rel], encoding="utf-8")
        else:
            docs[Path(rel)] = (ROOT / rel).read_text(encoding="utf-8")
    return docs, tracked


@functools.lru_cache(maxsize=None)
def parser_for(tool: str):
    # Load only these trusted local entry points. Never import a path from a leaf.
    if tool == "agentctl":
        from agentctl import cli
        return cli.build_parser(allow_abbrev=False), cli.COMMANDS
    if tool not in PARSER_NAMES:
        raise ValueError(tool)
    module = runpy.run_path(str(ROOT / "scripts" / tool))
    return module["build_parser"](), None


def command_error(snippet: str) -> str | None:
    """Check exact verbs and flags even for fragments that omit session-specific inputs."""
    snippet = re.sub(r"^python3\s+(?:-B\s+)?", "", snippet.strip())
    tool = Path(snippet.split(maxsplit=1)[0]).name if snippet else ""
    if tool == "agentctl-cli.py":
        tool = "agentctl"
    if tool not in PARSER_NAMES:
        return None
    try:
        args = shlex.split(snippet)[1:]
    except ValueError as exc:
        return str(exc)
    if "--" in args:
        args = args[:args.index("--")]
    if not args:
        return None
    parser, handlers = parser_for(tool)
    verb = ""
    if tool != "spawn-specialist.py" and not args[0].startswith("-"):
        verb = args.pop(0)
        verbs = next(a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        if verb not in verbs:
            return f"unknown command {verb}"
        if handlers is not None:
            handler = handlers.get(verb)
            if handler is None or handler.__name__.endswith("_retired"):
                return f"inactive command {verb}"
        parser = verbs[verb]
    options = {flag: a for a in parser._actions for flag in a.option_strings}
    for i, word in enumerate(args):
        if not word.startswith("--"):
            continue
        flag, eq, value = word.partition("=")
        if flag not in options:
            return f"unknown option {flag}"
        action = options[flag]
        if eq and action.nargs == 0:
            return f"unexpected value for {flag}"
        if eq and action.choices and not value:
            return f"empty choice for {flag}"
        if not eq and i + 1 < len(args):
            value = args[i + 1]
        if (action.choices and value and not value.startswith(("<", "-", "…"))
                and value not in map(str, action.choices)):
            return f"unknown choice {value} for {flag}"
    if tool == "record-experience.py" and verb in {"extend", "set-last-verified"} and args:
        supplied = {token.split("=", 1)[0] for token in args}
        for action in parser._actions:
            if action.required and action.option_strings and not supplied.intersection(action.option_strings):
                return f"missing required option {action.option_strings[0]}"
    return None


def advice_errors(docs: dict[Path, str], tracked: set[str] | None, changed: set[str]):
    """Yield errors and review candidates separately. An index is a second display of the same advice."""
    pointers: dict[Path, list[str]] = {}
    # Supplement explicit dependencies with literal script references even in older leaves.
    # Match exact path components, so e.g. 'dates.py' cannot match 'memory_dates.py'.
    aliases: dict[str, set[str]] = {}
    for source in changed:
        if source.startswith("scripts/") and source.endswith((".py", ".sh")):
            for name in {source, source.removeprefix("scripts/"), Path(source).name}:
                aliases.setdefault(name, set()).add(source)
    for path, text in docs.items():
        if path.name == "MEMORY.md":
            for label, target, suffix in POINTER.findall(text):
                dest = (ROOT / path.parent / target).resolve()
                # The grounded-in list after an arrow is verified by verify-principle-provenance.
                pointers.setdefault(dest, []).append(suffix or label)
    for path, text in sorted(docs.items()):
        if path.name == "MEMORY.md":
            continue
        fm = forms.frontmatter_of(text)
        guidance = forms.field(fm, "guidance")
        case = forms.field(fm, "schema") == "difficulty/v1"
        managed = guidance is not None or forms.field(fm, "review_sources") is not None or CURRENT.search(text)
        if case or managed:
            shown = guidance if guidance is not None else forms.field(fm, "description")
            if (not shown or not shown.strip() or len(shown) > forms.GUIDANCE_MAX_CHARS
                    or "\n" in shown or "\r" in shown):
                yield "error", path, f"provide one complete guidance line within {forms.GUIDANCE_MAX_CHARS} characters"
            rows = pointers.get((ROOT / path).resolve(), [])
            if not rows or any(row != shown for row in rows):
                yield "error", path, "index pointer differs from guidance"
        try:
            sources = pp.parse_list(forms.field(fm, "review_sources") or "[]")
        except ValueError as exc:
            yield "error", path, str(exc)
            continue
        for source in sources:
            ref = Path(source)
            if (ref.is_absolute() or ".." in ref.parts or
                    (source not in tracked if tracked is not None else not (ROOT / ref).is_file())):
                yield "error", path, f"missing review source {source}"
        affected = set(sources) & changed
        if aliases:
            for match in MENTION.finditer(text):
                affected.update(aliases.get(match.group(), ()))
        if affected:
            yield "review", path, ", ".join(sorted(affected))
        active = [guidance or forms.field(fm, "description") or "", *CURRENT.findall(text)]
        for block in active:
            for snippet in CODE.findall(block):
                if issue := command_error(snippet):
                    yield "error", path, f"{issue} in `{snippet}`"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--since", metavar="REV", help="show dependencies changed since a local revision")
    args = parser.parse_args(argv)
    changed = set()
    if args.staged:
        changed = git_paths("diff", "--cached", "--name-only", "--no-renames")
    elif args.since:
        rev = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "--verify",
                                       "--end-of-options", args.since + "^{commit}"], text=True).strip()
        changed = git_paths("diff", "--name-only", "--no-renames", rev)
    if args.staged and not any(p == "CLAUDE.md" or p == "config.md" or
                               p.startswith(("memory-global/", "scripts/", "skills/")) for p in changed):
        print("verify-memory-guidance: no related paths staged")
        return 0
    docs, tracked = snapshot(args.staged)
    counts = {"error": 0, "review": 0}
    for kind, path, detail in advice_errors(docs, tracked, changed):
        counts[kind] += 1
        if args.staged and kind == "review" and counts[kind] > 6:
            continue
        print(f"  {kind}: {path}: {detail}")
    if args.staged and counts["review"] > 6:
        print("  Additional candidates omitted. Run scripts/verify-memory-guidance.py --since HEAD "
              "to review all working tree changes against HEAD.")
    print(f"verify-memory-guidance: {counts['error']} errors, {counts['review']} leaves to review")
    return int(bool(counts["error"]))


if __name__ == "__main__":
    sys.exit(main())
