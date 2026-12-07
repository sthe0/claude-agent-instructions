"""Admission of a declared acceptance home by the spawn guard.

The spawn guard refuses an agent home or config root outside the login home's config roots,
because an environment variable alone would hand a child user settings and an engine store that
nothing guards. A home is admitted here only when both hold:

* the user declared it: the declaration is the file `<login agent root>/agentctl/<DECLARATION_NAME>`,
  one line naming the home. It sits under agentctl's state directory, where the permission-surface
  guard (G1-state) refuses a session's own Edit, Write and Bash writes; that guard matches
  lexically, so a script file or an interpreter's own write goes unseen, as for settings.json;
* the login root's guards hold in it: its settings.json `hooks` block equals the login root's, and
  for an OpenCode spawn the installed gate shim is byte-equal to the login root's.

Nothing here reads the environment: the declaration is looked up under the login home the caller
passes in, never under a root a variable names.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Sequence

DECLARATION_NAME = "acceptance-home-declaration"
SHIM_RELATIVE = Path("opencode") / "agent-gates" / "agent-gates.ts"


def login_agent_root(login_home: str, root_names: Sequence[str]) -> Path:
    """The login home's agent root: the first of `root_names` that exists, else the first."""
    roots = [Path(login_home, name) for name in root_names]
    return next((root for root in roots if root.is_dir()), roots[0])


def declaration_path(login_home: str, root_names: Sequence[str]) -> Path:
    return login_agent_root(login_home, root_names) / "agentctl" / DECLARATION_NAME


def declared_home(login_home: str, root_names: Sequence[str]) -> str | None:
    """The realpath of the home the declaration names, or None when there is none."""
    try:
        text = declaration_path(login_home, root_names).read_text(encoding="utf-8")
    except OSError:
        return None
    lines = text.splitlines()
    named = lines[0].strip() if lines else ""
    return os.path.realpath(named) if os.path.isabs(named) else None


def home_is_declared(home: str, login_home: str, root_names: Sequence[str]) -> bool:
    return declared_home(login_home, root_names) == os.path.realpath(home)


def _hooks(root: Path) -> object:
    try:
        return json.loads((root / "settings.json").read_text(encoding="utf-8")).get("hooks")
    except (OSError, ValueError, AttributeError):
        return None


def guards_problem(home: str, login_home: str, root_names: Sequence[str], opencode: bool) -> str | None:
    """Which property of the login root's guards `home` lacks, or None when it has them all."""
    login = login_agent_root(login_home, root_names)
    expected = _hooks(login)
    if not expected:
        return f"the login root {login} registers no hooks to compare the declared home with"
    if _hooks(Path(home)) != expected:
        return f"the declared home {home} does not register the hooks of the login root {login}"
    if opencode:
        try:
            installed = (Path(home) / SHIM_RELATIVE).read_bytes()
            wanted = (login / SHIM_RELATIVE).read_bytes()
        except OSError:
            return f"the declared home {home} or the login root {login} has no installed gate shim"
        if installed != wanted:
            return f"the gate shim installed under the declared home {home} differs from the login root's"
    return None


def login_guards_hold(home: str, login_home: str, root_names: Sequence[str], opencode: bool) -> bool:
    return guards_problem(home, login_home, root_names, opencode) is None


def declared_home_admission(home: str, login_home: str, root_names: Sequence[str], opencode: bool) -> bool:
    """Whether the spawn guard admits `home` as an agent home: declared by the user, and carrying
    the login root's guards."""
    declared = home_is_declared(home, login_home, root_names)
    guards = login_guards_hold(home, login_home, root_names, opencode)
    return declared and guards


def declared_refusal(home: str, login_home: str, root_names: Sequence[str], opencode: bool) -> str | None:
    """Why a declared `home` is refused (it lacks a guard), or None when it is undeclared (the
    ordinary refusal applies) or admitted."""
    if not home_is_declared(home, login_home, root_names):
        return None
    return guards_problem(home, login_home, root_names, opencode)
