"""A rule the engine and the hooks share stands in one place.

A second copy of a rule answers like the first until one of them is edited. For the modules named
in SHARED, this looks through every other script for a function with the same body, whatever its
names, and for the same text or list of texts."""
from __future__ import annotations

import ast
import copy
import re
from pathlib import Path

import pytest
from conftest import SCRIPTS_DIR

WHOLE_MODULE = None
SHARED = {
    "lib/rules/plan_turn.py": WHOLE_MODULE,
    "lib/rules/task_reminders.py": WHOLE_MODULE,
    "si_feedback_detect.py": {"only_injected_context", "written_by_user", "_OTHER_AGENT_OPENINGS"},
}
SHORTEST_TELLING_TEXT = 40


class _NumberedNames(ast.NodeTransformer):
    def __init__(self):
        self.numbers: dict[str, int] = {}

    def visit_Name(self, node: ast.Name) -> ast.Name:
        return ast.Name(f"n{self.numbers.setdefault(node.id, len(self.numbers))}", node.ctx)


def _body(function: ast.FunctionDef) -> str:
    statements = function.body[1:] if ast.get_docstring(function) else function.body
    return ast.dump(_NumberedNames().visit(ast.Module(copy.deepcopy(statements), [])))


def _rule(source: str, names: set[str] | None) -> dict[str, str]:
    """What a copy would repeat, each with the name it has in the rule. The fixed parts of a text
    with values in it count each on its own."""
    rule = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef):
            docstring = node.body[0].value if ast.get_docstring(node) else None
            name = node.name
            contents = [_body(node), *(text for part in ast.walk(node)
                                       if isinstance(part, ast.Constant) and part is not docstring
                                       for text in _fixed_texts(part))]
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            contents = [text for part in ast.walk(node.value) for text in _fixed_texts(part)]
        else:
            continue
        if names is None or name in names:
            rule |= dict.fromkeys(contents, name)
    return rule


def _fixed_texts(node: ast.AST) -> list[str]:
    """The text of `node`, or of a template the parts between its placeholders."""
    text = _text(node)
    if text is None:
        return []
    parts = re.split(r"\{\w+\}", text)
    return [text] if len(parts) == 1 else [part for part in parts if len(part) >= SHORTEST_TELLING_TEXT]


def _text(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if len(node.value) >= SHORTEST_TELLING_TEXT else None
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        texts = [item.value for item in node.elts if isinstance(item, ast.Constant)]
        if texts and len(texts) == len(node.elts) and all(isinstance(text, str) for text in texts):
            return repr(sorted(texts))
    return None


def _copies(root: Path) -> list[str]:
    rules = {module: _rule((root / module).read_text(encoding="utf-8"), names)
             for module, names in SHARED.items()}
    for module, names in SHARED.items():
        missing = (names or set()) - set(rules[module].values())
        assert rules[module] and not missing, f"{module} no longer holds the rule: {sorted(missing)}"
    found = {}
    for path in sorted(root.rglob("*.py")):
        module = path.relative_to(root).as_posix()
        if module.startswith("tests/"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            is_function = isinstance(node, ast.FunctionDef)
            content = _body(node) if is_function else _text(node) or ""
            found |= {f"{module}:{node.lineno} repeats {name} of {home}": None
                      for home, rule in rules.items() if home != module
                      for part, name in rule.items()
                      if part == content or (not is_function and part in content)}
    return list(found)


def test_no_script_holds_a_second_copy_of_a_shared_rule():
    assert _copies(SCRIPTS_DIR) == []


@pytest.fixture
def shared_modules(tmp_path):
    for module in SHARED:
        target = tmp_path / module
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((SCRIPTS_DIR / module).read_bytes())
    return tmp_path


@pytest.mark.parametrize("copied", [
    '''
def _same_turn_denied(submitted, prompt, start):
    """Another docstring."""
    if start is not None:
        return submitted >= start
    if prompt is not None:
        return submitted >= prompt
    return False
''',
    '''
class Hook:
    def blank(self, text):
        return bool(text.strip()) and not strip_injected_context(text).strip()
''',
    '''
REASON = (
    "the plan was submitted this same turn — it cannot have rendered to the user yet "
    "(pre-tool-call text may never render); deliver the plan as this turn's FINAL text "
    "message and ask for approval next turn")
''',
    '''
def from_agent(text):
    return text.startswith(("<teammate-message", "<agent-message", "Another Claude session sent a message:"))
''',
    '''
def nudge(tool):
    print(f"Push first, then {tool}. Check integration authority separately. "
          "See memory-global/leaves/landing-discipline.md.")
''',
    '''
UNPUSHED_BRANCH_HINT = (
    "The working branch has unpushed commits. Honor a local-only order. "
    "For an approved remote delivery, push only to the agreed branch "
    "before the resolution AskUserQuestion. Check integration authority separately. "
    "See memory-global/leaves/landing-discipline.md.")
''',
    '''
OWN_BRANCHES = re.compile(r"^(trunk|master|main|develop|release[-/]|releases[-/]|stable)")
''',
    '''
def leftovers(names):
    return (f"Local branch tips reachable from origin/main: {names}. "
            "Check ownership, retained work and cleanup authorization. Preserve unrelated branches. "
            "See memory-global/leaves/landing-discipline.md.")
''',
], ids=["renamed function", "method", "text", "list of texts", "text with a value in it",
        "text with the value written out", "regular expression", "template filled in place"])
def test_a_planted_copy_is_found(shared_modules, copied):
    assert _copies(shared_modules) == []
    (shared_modules / "hook-copy.py").write_text(copied, encoding="utf-8")
    assert len(_copies(shared_modules)) == 1


def test_a_shared_module_that_is_gone_is_a_failure(shared_modules):
    (shared_modules / "lib/rules/plan_turn.py").unlink()
    with pytest.raises(FileNotFoundError):
        _copies(shared_modules)


def test_a_rule_that_left_its_module_is_a_failure(shared_modules):
    (shared_modules / "si_feedback_detect.py").write_text("def written_by_user(prompt):\n    return True\n")
    with pytest.raises(AssertionError, match="only_injected_context"):
        _copies(shared_modules)
