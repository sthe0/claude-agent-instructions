"""The reminders of lib/rules/task_reminders.py in the engine's own answers.

`status` lists every reminder that holds now. Any other command adds those that came to hold by it,
so a program without hooks still hears them at the moment it happens. A refusal to resolve can name
more: it also checks the progress reports of single stages.
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

from difficulty_channel import authority
from lib.rules import task_reminders
from lib.rules.event import Host

from .checkrun import _default_runner
from .state import RESOLUTION_ASK_MARKER, SessionState

GIT_LIMIT_SEC = 10
LAND_BRANCH_SCRIPT = Path(__file__).resolve().parents[1] / "land-branch.py"
HOST = Host()
UNTRANSLATED = ("env", "LC_ALL=C")
OUTSIDE_ANY_REPOSITORY = "not a git repository (or any"
PUSH_DENIED = re.compile(
    r"permission\b.*\bdenied|authentication failed|could not read username|\b403\b", re.IGNORECASE)
NO_ANSWER_FROM_GIT = (
    f"Git failed or gave no full answer within {GIT_LIMIT_SEC} seconds, so advice about branches "
    "that wait for landing, a push or cleanup may be missing here."
)


def due(state: SessionState | None) -> list[task_reminders.Reminder]:
    return task_reminders.due(state.to_dict(), HOST, RESOLUTION_ASK_MARKER) if state else []


def owed_before(args, store) -> list[task_reminders.Reminder]:
    session = getattr(args, "session", None)
    try:
        return due(store.load(session)) if session else []
    except Exception:
        return []  # a state that does not load is the command's own error to report


def add_new(args, before: list[task_reminders.Reminder], saved: SessionState | None, directive) -> None:
    """Put what `saved` owes and `before` did not into the answer of the command that saved it."""
    if (not directive.ok or saved is None or saved.session_id != getattr(args, "session", None)
            or not isinstance(directive.data, dict)):
        return
    try:
        new = [r.text for r in task_reminders.newly_due(before, due(saved))]
    except Exception as exc:
        directive.data["reminders_error"] = type(exc).__name__
        return
    if new:
        directive.data["reminders"] = new
        directive.detail = "\n".join([directive.detail, *new])


class _GitWithinLimit:
    """Asks every question within one time limit. `silent` tells that some got no answer."""

    def __init__(self):
        self._deadline = time.monotonic() + GIT_LIMIT_SEC
        self.silent = False

    def _run(self, argv: list[str]):
        left = self._deadline - time.monotonic()
        try:
            done = _default_runner(left)([*UNTRANSLATED, *argv]) if left > 0 else None
        except OSError:
            done = None
        if done is None or done.timed_out:
            self.silent = True
            return None
        return done

    def ask(self, argv: list[str], expected: tuple[int, ...] = (0,)) -> str | None:
        done = self._run(argv)
        if done is None:
            return None
        if done.returncode not in expected:
            self.silent = True
        return done.stdout.strip() if done.returncode == 0 else None

    def has_commits(self, tree: str) -> bool:
        """Whether `tree` is a git work tree with a commit. Git ends with 128 both outside a
        repository and in one it cannot open. Its message tells them apart, except for a damaged
        repository, which only its `.git` gives away. On a branch without a commit other branches
        get no advice either."""
        inside = self._run(["git", "-C", tree, "rev-parse", "--is-inside-work-tree"])
        if inside is None:
            return False
        if inside.returncode != 0:
            self.silent = (OUTSIDE_ANY_REPOSITORY not in inside.stderr
                           or os.path.lexists(os.path.join(tree, ".git")))
            return False
        return bool(inside.stdout.strip() == "true"
                    and self.ask(["git", "-C", tree, "rev-parse", "--verify", "--quiet", "HEAD"], (0, 1)))

    def push_exit_code(self, argv: list[str]) -> int:
        """A push refused for an old branch still shows the right to push. One the remote denied
        shows there is none. Any other failure shows neither."""
        done = self._run(["git", "-C", str(authority.REPO_ROOT), *argv[1:]])
        if done is None:
            return 1
        if done.returncode == 0 or "[rejected]" in done.stderr:
            return 0
        if not PUSH_DENIED.search(done.stderr):
            self.silent = True
        return done.returncode


def branch_advice(state: SessionState) -> list[str]:
    """What git shows about the tree the work lands from, when landing or closing is next."""
    raw = state.to_dict()
    if task_reminders.landing_waived(raw) or not (
            task_reminders.landing_pending(raw) or task_reminders.resolution_open(raw)):
        return []
    git = _GitWithinLimit()
    try:
        delivery_tree = task_reminders.delivery_dir(raw, ".")
    except OSError:  # a dead mount, or a directory closed to this user
        return [NO_ANSWER_FROM_GIT]
    if not git.has_commits(delivery_tree):
        return [NO_ANSWER_FROM_GIT] if git.silent else []

    def an_advice_is_missing() -> None:
        git.silent = True

    def may_push() -> bool:
        return authority.is_author(lambda: authority.probe_push_capability(git.push_exit_code))

    def leftover(tree: str) -> str | None:
        """Without a remote trunk no branch can be merged into it. Git would fail on every
        comparison, and that would pass for a missing answer."""
        if not git.ask(["git", "-C", tree, "rev-parse", "--verify", "--quiet", "origin/main"], (0, 1)):
            return None
        return task_reminders.leftover_advice(git.ask, tree, "main", "origin")

    found = task_reminders.branch_advice(
        delivery_tree,
        lambda tree: task_reminders.landable_advice(
            git.ask, [sys.executable, str(LAND_BRANCH_SCRIPT)], tree, HOST),
        lambda tree: task_reminders.unpushed_advice(git.ask, tree, HOST),
        leftover,
        lambda tree: task_reminders.direct_push_advice(tree, authority.REPO_ROOT, may_push),
        on_error=an_advice_is_missing,
    )
    return [*found, NO_ANSWER_FROM_GIT] if git.silent else found
