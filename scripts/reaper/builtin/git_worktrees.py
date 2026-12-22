"""Reaper `git-worktrees`: stale linked worktrees of the instructions repo.

Difficulty removed: `git worktree remove`'s own trap-cleanup (e.g. land-branch.py's EXIT
trap) only fires on a graceful exit, so a SIGKILLed benchmark or scratch run leaves its
directory and `.git/worktrees/<name>` registration behind, and `git worktree prune`
cannot reap a worktree whose directory still exists. Branch worktrees of landed work
piled up the same way, and the earlier sweep neither saw them (it skipped every worktree
on a branch) nor said what it kept (it compared temp roots without realpath, so
TMPDIR=/var/tmp, which resolves to another directory, never matched).

scan() returns exactly one verdict for every `git worktree list --porcelain` entry except
the first (the main checkout). Two kinds of removal candidate:

  detached  under a temp root (/tmp/cc-scratch, $TMPDIR), older than MIN_AGE_HOURS,
            unowned, clean, and its HEAD an ancestor of origin/main (so no commit is
            lost). A dirty one is dead-lettered (a diff snapshot is written to
            ctx.deadletter_dir), never removed.
  branch    anywhere, except branch main: older than MIN_AGE_HOURS, unowned, clean
            (`git status --porcelain` empty, untracked files count) and landed
            (`git cherry origin/main <branch>` prints no '+' line). First
            `<iso-time> <branch> <sha> <path>` is appended to
            <dead-letter dir>/reaped-branches.log, then the worktree goes, and only
            then `git branch -D` runs.
  unlanded  the opt-in kind (`git-worktrees-unlanded = true` in the machine's
            opt-in.toml, off by default; `[params.git-worktrees-unlanded]
            floor_days`, default 60): a branch worktree with commits origin lacks
            is removed only when it is unowned and unheld, its whole tree is idle
            past the floor by the newest mtime outside `.git` and the regenerable
            caches, it holds no uncommitted and no untracked file, its ignored
            files are only those caches, no mount point and no nested git entry
            sits inside it, and no probe errored. Its local branch is preserved:
            this kind never runs `git branch -D`, so the branch still points at
            the same commit after the worktree is gone. Any probe error keeps it.

The unlanded kind consults `<agent home>/reaper/worktree-overrides.toml` (resolved
through ``lib/config_root.py``) before the rule: an `[[override]]` row with ``keep``
is honoured from then on, ``allow_below_floor`` and ``allow_ignored`` widen exactly
the named checks for that path, and ``allow_publish`` enables the publication
option; the file's top-level ``secrets_check_command`` is the machine seam for the
committed-secrets gate of ``publish()``.

``publish(worktree, ctx)`` is the supervised pass's publication step, never called
by a throttled pass: it commits the uncommitted edits (modified and untracked
files, never ignored), runs the pre-push gates over the outgoing range (org
neutrality always, the secrets seam when configured — unset or failing refuses),
pushes ``refs/heads/<branch>:refs/heads/backup/<branch>`` and reads the ref back;
it returns the row fields only when the remote ref equals the local head.
``worktree_detail(path, ctx)`` and ``apply_answer(path, answer, ctx)`` carry the
same rule set to ``scripts/worktree-pass.py``, the thin supervised CLI; no timer is
added anywhere.

Removal is never forced: git itself refuses a worktree that turned dirty since the
scan, and the runner keeps it.

Stale unowned branch worktrees with unlanded commits or local changes are kept; once one
is older than REPORT_AGE_HOURS it is flagged `report` and summary() names the count.
Every per-item error resolves to keep. Paths are compared by realpath, because git prints
resolved paths while a temp root or a session's cwd may be spelled through a symlink.

Backup duty (``upkeep``, run only by ``runner --upkeep-only``): a worktree branch is the
only copy of its commits, and a session that dies before landing takes it with the
machine. Every branch of a worktree (main, master and release-* excepted) that holds
commits origin lacks (`git cherry origin/main` prints a '+', and `refs/remotes/origin/<b>`
is missing or not containing the tip) is pushed with a plain `git push origin
refs/heads/<b>:refs/heads/<b>`: never forced, never a working-tree operation, so only
committed work travels. A branch whose origin counterpart is not an ancestor of it
(diverged) is reported and left alone. The outgoing patch is checked by
check-org-neutral.py first. Every outcome is one JSON line in
<agent home>/reaper/branch-backup.jsonl. Candidates come from local refs only; a
successful push updates `refs/remotes/origin/<b>`, which is what makes a rerun a no-op.
"""
from __future__ import annotations

import dataclasses
import fnmatch
import json
import os
import shlex
import signal
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from lib import config_root
from reaper import liveness, opt_in
from reaper.contract import KEEP, REMOVE, ReapContext, RemovalRefused, Verdict

NAME = "git-worktrees"
WANTS_VETO_PATHS = True
THROTTLE_HOURS = 24.0
MIN_AGE_HOURS = 24.0
REPORT_AGE_HOURS = 7 * 24.0
GIT_TIMEOUT_S = 10
PUSH_TIMEOUT_S = 60
CHECK_TIMEOUT_S = 30
DU_TIMEOUT_S = 30
SSH_CONNECT_TIMEOUT_S = 10
TRUNK_REF = "origin/main"
MAIN_BRANCH_REF = "refs/heads/main"
REAPED_BRANCHES_LOG = "reaped-branches.log"
BACKUP_LOG = "branch-backup.jsonl"
CHECKER_RELPATH = "scripts/check-org-neutral.py"
UNBACKED_TAG = "unbacked"

UNLANDED_OPT_IN = "git-worktrees-unlanded"
UNLANDED_FLOOR_DAYS = 60
FLOOR_KEY = "floor_days"
OVERRIDES_NAME = "worktree-overrides.toml"
SECRETS_KEY = "secrets_check_command"
BACKUP_REF_PREFIX = "refs/heads/backup/"
CACHE_DIR_NAMES = frozenset({"__pycache__", ".pytest_cache"})
CACHE_FILE_GLOBS = ("*.pyc",)
PUBLISH_COMMIT_MESSAGE = "worktree-pass: publication commit before the backup push"

REPO_ROOT = str(Path(__file__).resolve().parents[3])
_RUNNER_CHECKOUT = REPO_ROOT


@dataclass
class WorktreeInfo:
    path: str
    head: str = ""
    branch: "str | None" = None
    detached: bool = False
    bare: bool = False
    locked: bool = False


def parse_worktree_porcelain(text: str) -> "list[WorktreeInfo]":
    """Parse `git worktree list --porcelain` output; pure, so testable on captured text."""
    worktrees: "list[WorktreeInfo]" = []
    current: "WorktreeInfo | None" = None
    for line in text.splitlines():
        if line.startswith("worktree "):
            if current is not None:
                worktrees.append(current)
            current = WorktreeInfo(path=line[len("worktree "):])
        elif current is None:
            continue
        elif line == "bare":
            current.bare = True
        elif line.startswith("HEAD "):
            current.head = line[len("HEAD "):]
        elif line.startswith("branch "):
            current.branch = line[len("branch "):]
        elif line == "detached":
            current.detached = True
        elif line == "locked" or line.startswith("locked "):
            current.locked = True
    if current is not None:
        worktrees.append(current)
    return worktrees


def temp_roots() -> "list[str]":
    roots = ["/tmp/cc-scratch"]
    tmpdir = os.environ.get("TMPDIR")
    if tmpdir and os.path.normpath(tmpdir) not in roots:
        roots.append(os.path.normpath(tmpdir))
    return roots


def is_temp_root(path: str, roots: "list[str]") -> bool:
    """Both sides are resolved: git prints real paths, while TMPDIR may name a symlink."""
    real = os.path.realpath(path)
    for root in roots:
        root = os.path.realpath(root)
        if real == root or real.startswith(root + os.sep):
            return True
    return False


def age_hours(path: str, now_ts: float) -> float:
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return 0.0  # unknown age -> treat as fresh -> spared
    return max(0.0, (now_ts - mtime) / 3600.0)


def _git(repo: str, *args: str, timeout: float = GIT_TIMEOUT_S) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout,
    )


def _git_checked(repo: str, *args: str) -> str:
    out = _git(repo, *args)
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out.stdout


def list_worktrees() -> "list[WorktreeInfo]":
    return parse_worktree_porcelain(_git_checked(REPO_ROOT, "worktree", "list", "--porcelain"))


def is_dirty(path: str) -> bool:
    try:
        out = _git(path, "status", "--porcelain")
    except Exception:
        return True  # can't prove clean -> treat as dirty -> never removed
    if out.returncode != 0:
        return True
    return bool(out.stdout.strip())


def unlanded_count(repo: str, branch_ref: str) -> int:
    """Commits on ``branch_ref`` with no patch-equivalent on origin/main (`git cherry` '+' lines)."""
    out = _git_checked(repo, "cherry", TRUNK_REF, branch_ref)
    return sum(1 for line in out.splitlines() if line.startswith("+"))


def classify_detached(
    age_h: float, dirty: bool, owned: bool, min_age_hours: float = MIN_AGE_HOURS,
) -> "tuple[str, str]":
    if age_h < min_age_hours:
        return KEEP, f"fresh ({age_h:.1f}h < {min_age_hours:.0f}h floor)"
    if owned:
        return KEEP, "owned by a live/heartbeated session"
    if dirty:
        return KEEP, "dirty working tree — never force-removed"
    return REMOVE, "detached, temp-root, stale, unowned, clean"


def _short(branch_ref: str) -> str:
    return branch_ref[len("refs/heads/"):] if branch_ref.startswith("refs/heads/") else branch_ref


def _holds_current_process(path: str) -> bool:
    real = os.path.realpath(path)
    held = [_RUNNER_CHECKOUT]
    try:
        held.append(os.getcwd())
    except OSError:
        pass
    return any(
        os.path.realpath(h) == real or os.path.realpath(h).startswith(real + os.sep) for h in held
    )


# ── the unlanded kind (opt-in) ─────────────────────────────────────────────

def unlanded_enabled() -> bool:
    """The machine opt-in for the unlanded kind (the boolean key, nothing else, means on)."""
    return opt_in.enabled(UNLANDED_OPT_IN)


def unlanded_floor_days() -> int:
    """The idle floor in days: ``[params.git-worktrees-unlanded] floor_days``, default 60."""
    value = opt_in.params(UNLANDED_OPT_IN).get(FLOOR_KEY)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return UNLANDED_FLOOR_DAYS
    return value


def overrides_path() -> Path:
    return config_root.agent_home() / "reaper" / OVERRIDES_NAME


@dataclass(frozen=True)
class Override:
    path: str
    keep: bool = False
    keep_reason: str = ""
    allow_publish: bool = False
    allow_below_floor: bool = False
    allow_ignored: bool = False


def load_overrides() -> "dict[str, Override]":
    """``[[override]]`` rows of worktree-overrides.toml keyed by normalized absolute path;
    a missing or malformed file, and a row without an absolute ``path``, are skipped."""
    try:
        with open(overrides_path(), "rb") as handle:
            doc = tomllib.load(handle)
    except (OSError, ValueError):
        return {}
    out: "dict[str, Override]" = {}
    for row in doc.get("override", []) or []:
        if not isinstance(row, dict):
            continue
        path = row.get("path")
        if not isinstance(path, str) or not os.path.isabs(path):
            continue
        reason = row.get("keep_reason")
        out[os.path.normpath(path)] = Override(
            path=os.path.normpath(path),
            keep=row.get("keep") is True,
            keep_reason=reason if isinstance(reason, str) else "",
            allow_publish=row.get("allow_publish") is True,
            allow_below_floor=row.get("allow_below_floor") is True,
            allow_ignored=row.get("allow_ignored") is True,
        )
    return out


def _override_for(path: str) -> "Override | None":
    """The override row for ``path``, tried by its normalized spelling and its real one."""
    try:
        overrides = load_overrides()
    except Exception:
        return None
    real = os.path.realpath(path)
    for key in (os.path.normpath(path), real, os.path.normpath(real)):
        if key in overrides:
            return overrides[key]
    return None


def secrets_check_command() -> "str | None":
    """The machine seam for the committed-secrets gate (the overrides file's top-level
    key); None when the file or the key is absent or empty."""
    try:
        with open(overrides_path(), "rb") as handle:
            doc = tomllib.load(handle)
    except (OSError, ValueError):
        return None
    command = doc.get(SECRETS_KEY)
    return command if isinstance(command, str) and command.strip() else None


@dataclass
class StatusInventory:
    uncommitted: "list[str]"
    untracked: "list[str]"
    ignored: "list[str]"  # the non-regenerable ignored entries only


def _is_cache_file(name: str) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in CACHE_FILE_GLOBS)


def _is_regenerable(relative: str) -> bool:
    """An ignored path is regenerable when its basename matches a cache glob or it sits
    inside a cache directory (fnmatch, no regex)."""
    parts = relative.split("/")
    if any(part in CACHE_DIR_NAMES for part in parts):
        return True
    return _is_cache_file(parts[-1])


def status_inventory(path: str) -> "StatusInventory | None":
    """Uncommitted, untracked and non-cache ignored entries of one worktree; None when git
    cannot answer. Untracked files count (``--untracked-files=all``), ignored entries are
    listed with ``--ignored=matching`` and only the non-regenerable ones are kept."""
    out = _git(path, "status", "--porcelain", "-z", "--untracked-files=all",
               "--ignored=matching")
    if out.returncode != 0:
        return None
    uncommitted: "list[str]" = []
    untracked: "list[str]" = []
    ignored: "list[str]" = []
    for record in out.stdout.split("\x00"):
        if len(record) < 4:
            continue
        code, name = record[:2], record[3:]
        if code == "!!":
            if not _is_regenerable(name):
                ignored.append(name)
        elif code == "??":
            untracked.append(name)
        else:
            uncommitted.append(name)
    return StatusInventory(uncommitted, untracked, ignored)


@dataclass
class TreeFacts:
    newest_mtime: float
    mount_inside: "str | None"
    nested_git: "str | None"


def _st_dev(path: str) -> "int | None":
    """The device of one path (lstat); the seam a test plants a differing value through,
    so the mount clause is provable without a real mount."""
    try:
        return os.lstat(path).st_dev
    except OSError:
        return None


def walk_facts(root: str) -> TreeFacts:
    """The unlanded kind's idle clock and its mount/nested-git findings for one tree.

    ``newest_mtime`` is the newest mtime among the worktree's own entries outside ``.git``
    (its own pointer at the root) and the regenerable caches — a cache directory is still
    walked (a mount or nested git inside it is found) but its entries never tick the clock.
    ``mount_inside`` is the first entry on another device than the root (a mount, never
    entered); ``nested_git`` the first ``.git`` entry below the root. lstat only, one
    filesystem, no symlink followed. Raises OSError when the tree cannot be read in full.
    """
    root_dev = _st_dev(root)
    newest = os.lstat(root).st_mtime
    mount: "str | None" = None
    nested: "str | None" = None
    stack: "list[tuple[str, bool]]" = [(root, True)]
    while stack:
        current, counts = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                full = os.path.join(current, entry.name)
                st = entry.stat(follow_symlinks=False)
                dev = _st_dev(full)
                if root_dev is not None and dev is not None and dev != root_dev:
                    mount = mount or full
                    continue  # never enter a mount
                if entry.name == ".git" and current == root:
                    continue  # the worktree's own pointer
                if entry.is_dir(follow_symlinks=False):
                    if entry.name == ".git":
                        nested = nested or full  # a nested repository's store
                        continue
                    stack.append((full, counts and entry.name not in CACHE_DIR_NAMES))
                    continue
                if entry.name == ".git":
                    nested = nested or full  # a nested worktree's pointer file
                    continue
                if counts and not _is_cache_file(entry.name):
                    newest = max(newest, st.st_mtime)
    return TreeFacts(newest, mount, nested)


def _clip(names: "list[str]", limit: int = 5) -> str:
    shown = ", ".join(names[:limit])
    return shown + (f" (+{len(names) - limit} more)" if len(names) > limit else "")


def _judge_unlanded(
    wt: WorktreeInfo, ctx: ReapContext, repo: str, ahead: int, stale_for_report: bool,
) -> Verdict:
    """The opt-in unlanded kind: REMOVE only when every clause holds, else a keep that
    names what failed. The overrides file is consulted before the rule."""
    override = _override_for(wt.path)
    if override is not None and override.keep:
        return Verdict(wt.path, KEEP, override.keep_reason or "kept by override",
                       report=stale_for_report)
    answers = liveness.path_holders([wt.path], ctx)
    answer = answers.get(wt.path)
    if answer is None or answer.status != liveness.FREE_STATUS:
        detail = answer.detail if answer is not None else "holder unknown"
        return Verdict(wt.path, KEEP, f"unlanded {ahead}, held ({detail})", report=stale_for_report)
    try:
        facts = walk_facts(wt.path)
    except OSError as exc:
        return Verdict(wt.path, KEEP, f"unlanded {ahead}, error: {exc}", report=stale_for_report)
    idle_days = max(0.0, (ctx.now - facts.newest_mtime) / 86400.0)
    floor = unlanded_floor_days()
    if idle_days < floor and not (override is not None and override.allow_below_floor):
        return Verdict(
            wt.path, KEEP,
            f"unlanded {ahead}, idle {idle_days:.1f}d under the {floor}d floor",
            report=stale_for_report)
    inventory = status_inventory(wt.path)
    if inventory is None:
        return Verdict(wt.path, KEEP, f"unlanded {ahead}, error: git status unreadable",
                       report=stale_for_report)
    if inventory.uncommitted or inventory.untracked:
        return Verdict(
            wt.path, KEEP,
            f"unlanded {ahead}, dirty: uncommitted [{_clip(inventory.uncommitted)}], "
            f"untracked [{_clip(inventory.untracked)}]",
            report=stale_for_report)
    if inventory.ignored and not (override is not None and override.allow_ignored):
        return Verdict(wt.path, KEEP,
                       f"unlanded {ahead}, ignored non-cache [{_clip(inventory.ignored)}]",
                       report=stale_for_report)
    if facts.mount_inside is not None:
        return Verdict(wt.path, KEEP,
                       f"unlanded {ahead}, mount inside: {facts.mount_inside} (never sized)",
                       report=stale_for_report)
    if facts.nested_git is not None:
        return Verdict(wt.path, KEEP,
                       f"unlanded {ahead}, nested git: {facts.nested_git}",
                       report=stale_for_report)
    return Verdict(
        wt.path, REMOVE,
        f"unlanded {ahead}, clean, idle {idle_days:.0f}d past floor, unowned; branch preserved")


def _evaluate_branch(wt: WorktreeInfo, ctx: ReapContext, repo: str, age_h: float) -> Verdict:
    if age_h < MIN_AGE_HOURS:
        return Verdict(wt.path, KEEP, f"fresh ({age_h:.1f}h < {MIN_AGE_HOURS:.0f}h floor)")
    override = _override_for(wt.path)
    if override is not None and override.keep:
        return Verdict(wt.path, KEEP, override.keep_reason or "kept by override")
    if ctx.owned_path(wt.path):
        return Verdict(wt.path, KEEP, "owned by a live/heartbeated session")
    stale_for_report = age_h >= REPORT_AGE_HOURS
    ahead = unlanded_count(repo, wt.branch)
    if ahead and unlanded_enabled():
        return _judge_unlanded(wt, ctx, repo, ahead, stale_for_report)
    if is_dirty(wt.path):
        return Verdict(wt.path, KEEP, "dirty", report=stale_for_report)
    if ahead:
        return Verdict(wt.path, KEEP, f"unlanded {ahead}", report=stale_for_report)
    return Verdict(wt.path, REMOVE, "landed branch worktree, stale, unowned, clean")


def head_in_trunk(path: str) -> bool:
    """True if the worktree's HEAD is an ancestor of origin/main; raises if git cannot tell."""
    out = _git(path, "merge-base", "--is-ancestor", "HEAD", TRUNK_REF)
    if out.returncode not in (0, 1):
        raise RuntimeError(f"git merge-base --is-ancestor failed: {out.stderr.strip()}")
    return out.returncode == 0


def _evaluate_detached(wt: WorktreeInfo, ctx: ReapContext, roots: "list[str]", age_h: float) -> Verdict:
    if not is_temp_root(wt.path, roots):
        return Verdict(wt.path, KEEP, "not under temp root")
    dirty = is_dirty(wt.path)
    verdict, reason = classify_detached(age_h, dirty, ctx.owned_path(wt.path))
    if verdict == KEEP and dirty and ctx.due and not ctx.dry_run:
        write_deadletter(wt, ctx)
    if verdict == REMOVE and not head_in_trunk(wt.path):
        return Verdict(wt.path, KEEP, f"detached HEAD not in {TRUNK_REF}")
    return Verdict(wt.path, verdict, reason)


def _evaluate(wt: WorktreeInfo, ctx: ReapContext, roots: "list[str]", repo: str) -> Verdict:
    if not os.path.isdir(wt.path):
        return Verdict(wt.path, KEEP, "missing directory")
    if wt.locked:
        return Verdict(wt.path, KEEP, "locked")
    if wt.bare:
        return Verdict(wt.path, KEEP, "bare (main-repo) worktree, never touched")
    if wt.branch == MAIN_BRANCH_REF:
        return Verdict(wt.path, KEEP, "main branch")
    if _holds_current_process(wt.path):
        return Verdict(wt.path, KEEP, "current checkout")
    age_h = age_hours(wt.path, ctx.now)
    if wt.branch:
        return _evaluate_branch(wt, ctx, repo, age_h)
    if wt.detached:
        return _evaluate_detached(wt, ctx, roots, age_h)
    return Verdict(wt.path, KEEP, "unrecognised HEAD state")


def scan(ctx: ReapContext) -> "list[Verdict]":
    worktrees = list_worktrees()
    if not worktrees:
        return []
    repo = worktrees[0].path
    roots = temp_roots()
    veto_paths = ctx.veto_paths if not ctx.due and not ctx.dry_run else None
    verdicts: "list[Verdict]" = []
    for wt in worktrees[1:]:
        try:
            if veto_paths is not None:
                # Keep by default, including if a symlink moves after the
                # proposal snapshot. Judge every possible overlap in full.
                real = os.path.realpath(wt.path)
                if not any(os.path.commonpath((real, p)) in (real, p) for p in veto_paths):
                    verdicts.append(Verdict(wt.path, KEEP, "outside proposed removals"))
                    continue
            verdict = _evaluate(wt, ctx, roots, repo)
            verdicts.append(verdict if veto_paths is not None else _tag_unbacked(repo, wt, verdict))
        except Exception as exc:
            verdicts.append(Verdict(wt.path, KEEP, f"error: {type(exc).__name__}: {exc}"))
    return verdicts


def _tag_unbacked(repo: str, wt: WorktreeInfo, verdict: Verdict) -> Verdict:
    if not wt.branch:
        return verdict
    try:
        item = backup_state(repo, _short(wt.branch), wt.head)
    except Exception:
        return verdict
    if item is None:
        return verdict
    return dataclasses.replace(verdict, tags=verdict.tags + (UNBACKED_TAG,))


def write_deadletter(wt: WorktreeInfo, ctx: ReapContext) -> None:
    try:
        ctx.deadletter_dir.mkdir(parents=True, exist_ok=True)
        name = f"{os.path.basename(wt.path.rstrip('/'))}-{int(ctx.now)}.diff"
        status = _git(wt.path, "status", "--porcelain")
        diff = _git(wt.path, "diff", "HEAD")
        (ctx.deadletter_dir / name).write_text(
            f"# worktree: {wt.path}\n# status --porcelain:\n{status.stdout}\n"
            f"# diff HEAD:\n{diff.stdout}",
            encoding="utf-8",
        )
    except Exception:
        pass  # dead-lettering is best-effort; never blocks the keep decision


def _record_reaped_branch(ctx: ReapContext, branch: str, sha: str, path: str) -> None:
    stamp = datetime.fromtimestamp(ctx.now, timezone.utc).isoformat(timespec="seconds")
    ctx.deadletter_dir.mkdir(parents=True, exist_ok=True)
    with (ctx.deadletter_dir / REAPED_BRANCHES_LOG).open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp} {branch} {sha} {path}\n")


def _find_entry(path: str, entries: "list[WorktreeInfo]") -> "WorktreeInfo | None":
    """The linked-worktree entry of ``path`` (realpath on both sides), else None."""
    real = os.path.realpath(path)
    return next((e for e in entries[1:] if os.path.realpath(e.path) == real), None)


def remove(path: str, ctx: ReapContext) -> None:
    entries = list_worktrees()
    entry = _find_entry(path, entries)
    if entry is None:
        raise RuntimeError(f"{path} is not a linked worktree")
    if entry.branch == MAIN_BRANCH_REF:
        raise RuntimeError(f"{path} is on branch main")
    repo = entries[0].path
    branch = _short(entry.branch) if entry.branch else None
    if branch:
        ahead = unlanded_count(repo, entry.branch)
        if ahead:
            _remove_unlanded(entry, ctx, repo, branch, ahead)
            return
        _record_reaped_branch(ctx, branch, entry.head, entry.path)
    # Unforced on purpose: git itself refuses a worktree that turned dirty since the scan.
    _git_checked(repo, "worktree", "remove", entry.path)
    if branch:
        _git_checked(repo, "branch", "-D", branch)


def _remove_unlanded(
    entry: WorktreeInfo, ctx: ReapContext, repo: str, branch: str, ahead: int,
) -> None:
    """The unlanded kind: re-judged under the machine opt-in, removed unforced, the local
    branch preserved — ``git branch -D`` never runs on this path, so the branch still
    points at the same commit after the worktree is gone."""
    if not unlanded_enabled():
        raise RemovalRefused(f"opt-in `{UNLANDED_OPT_IN}` is off; branch preserved")
    verdict = _judge_unlanded(entry, ctx, repo, ahead, True)
    if verdict.action != REMOVE:
        raise RemovalRefused(verdict.reason)
    _git_checked(repo, "worktree", "remove", entry.path)


@dataclass
class BackupItem:
    branch: str
    sha: str
    diverged: bool = False
    base: str = TRUNK_REF
    error: str = ""


def is_trunk_branch(name: str) -> bool:
    return name in ("main", "master") or name.startswith(("release-", "release/"))


def _is_ancestor(repo: str, ancestor: str, descendant: str) -> bool:
    out = _git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    if out.returncode not in (0, 1):
        raise RuntimeError(f"git merge-base --is-ancestor failed: {out.stderr.strip()}")
    return out.returncode == 0


def _ref_exists(repo: str, ref: str) -> bool:
    out = _git(repo, "rev-parse", "--verify", "--quiet", ref)
    if out.returncode not in (0, 1):
        raise RuntimeError(f"git rev-parse {ref} failed: {out.stderr.strip()}")
    return out.returncode == 0


def backup_state(repo: str, branch: str, sha: str) -> "BackupItem | None":
    """The branch as a backup candidate, or None when it needs none (local refs only)."""
    if is_trunk_branch(branch):
        return None
    if unlanded_count(repo, f"refs/heads/{branch}") == 0:
        return None
    remote = f"refs/remotes/origin/{branch}"
    if not _ref_exists(repo, remote):
        return BackupItem(branch, sha)
    if _is_ancestor(repo, sha, remote):
        return None
    return BackupItem(branch, sha, diverged=not _is_ancestor(repo, remote, sha), base=f"origin/{branch}")


def backup_candidates(repo: str) -> "list[BackupItem]":
    entries = parse_worktree_porcelain(_git_checked(repo, "worktree", "list", "--porcelain"))
    items: "list[BackupItem]" = []
    seen: "set[str]" = set()
    for wt in entries:
        if wt.bare or wt.detached or not wt.branch or not wt.branch.startswith("refs/heads/"):
            continue
        branch = _short(wt.branch)
        if branch in seen:
            continue
        seen.add(branch)
        try:
            item = backup_state(repo, branch, wt.head)
        except Exception as exc:
            item = BackupItem(branch, wt.head, error=f"{type(exc).__name__}: {exc}")
        if item is not None:
            items.append(item)
    return items


def _org_neutral_block(repo: str, item: BackupItem, checker: str) -> "str | None":
    """None when the outgoing patch passes the org-neutral check, else the blocked detail."""
    try:
        patch = subprocess.run(
            ["git", "-C", repo, "log", "-p", "--no-color", "--no-ext-diff", f"{item.base}..refs/heads/{item.branch}"],
            capture_output=True, timeout=CHECK_TIMEOUT_S,
        )
        if patch.returncode != 0:
            return "checker error"
        verdict = subprocess.run(
            [sys.executable or "python3", checker, "-"],
            input=patch.stdout, capture_output=True, cwd=repo, timeout=CHECK_TIMEOUT_S,
        )
    except Exception:
        return "checker error"
    if verdict.returncode == 0:
        return None
    return "org-neutral" if verdict.returncode == 1 else "checker error"


def push_env(repo: str) -> "dict[str, str]":
    """Non-interactive push environment; a configured ssh command is extended, not replaced."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    base = env.get("GIT_SSH_COMMAND", "").strip()
    if not base:
        try:
            base = _git(repo, "config", "--get", "core.sshCommand").stdout.strip()
        except Exception:
            base = ""
    if not base and env.get("GIT_SSH"):
        return env
    env["GIT_SSH_COMMAND"] = f"{base or 'ssh'} -o BatchMode=yes -o ConnectTimeout={SSH_CONNECT_TIMEOUT_S}"
    return env


def _run_bounded(argv: "list[str]", env: "dict[str, str]", timeout: float) -> subprocess.CompletedProcess:
    """Run ``argv`` in its own process group and kill the whole group on timeout, so a
    wedged ssh child cannot outlive the push."""
    proc = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env, start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.communicate(timeout=GIT_TIMEOUT_S)
        except Exception:
            pass
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def _push(repo: str, branch: str) -> "tuple[str, str]":
    refspec = f"refs/heads/{branch}:refs/heads/{branch}"
    try:
        out = _run_bounded(["git", "-C", repo, "push", "origin", refspec], push_env(repo), PUSH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return "timeout", f"push exceeded {PUSH_TIMEOUT_S}s"
    if out.returncode == 0:
        return "pushed", ""
    lines = [line.strip() for line in (out.stderr or "").splitlines() if line.strip()]
    refusal = next((line for line in lines if "rejected" in line), None)
    detail = (refusal or (lines[-1] if lines else f"git push exited {out.returncode}"))[:300]
    return ("rejected" if refusal else "error"), detail


def _back_up(repo: str, ctx: ReapContext, item: BackupItem, checker: str) -> "tuple[str, str]":
    if item.error:
        return "error", item.error
    if item.diverged:
        return "diverged", "diverged, not force-pushed"
    blocked = _org_neutral_block(repo, item, checker)
    if blocked:
        return "blocked", blocked
    if ctx.dry_run:
        return "would-push", ""
    return _push(repo, item.branch)


def backup_log_path() -> Path:
    return config_root.agent_home() / "reaper" / BACKUP_LOG


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _append_backup_log(log_path: Path, ctx: ReapContext, item: BackupItem, outcome: str, detail: str) -> None:
    record = {"ts": _iso(ctx.now), "branch": item.branch, "sha": item.sha, "outcome": outcome, "detail": detail}
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _report_line(outcome: str, item: BackupItem, detail: str) -> str:
    word = outcome.upper()
    if outcome == "diverged":
        return f"{NAME} {word} {item.branch}"
    return f"{NAME} {word} {item.branch} {item.sha}" + (f" {detail}" if detail else "")


def backup_push(
    repo: str, ctx: ReapContext, *, checker: "str | None" = None, log_path: "Path | None" = None,
) -> "list[str]":
    """Back up every candidate of ``repo``; one report line per branch, never raises per branch."""
    checker = checker or os.path.join(REPO_ROOT, CHECKER_RELPATH)
    log_path = log_path or backup_log_path()
    lines: "list[str]" = []
    for item in backup_candidates(repo):
        try:
            outcome, detail = _back_up(repo, ctx, item, checker)
        except Exception as exc:
            outcome, detail = "error", f"{type(exc).__name__}: {exc}"
        if not ctx.dry_run:
            _append_backup_log(log_path, ctx, item, outcome, detail)
        lines.append(_report_line(outcome, item, detail))
    return lines


# ── the supervised pass: publication, detail listing, recorded answers ─────

def _push_refspec(repo: str, refspec: str) -> "tuple[str, str]":
    """A plain (never forced) push of ``refspec`` to origin; bounded and non-interactive."""
    try:
        out = _run_bounded(["git", "-C", repo, "push", "origin", refspec],
                           push_env(repo), PUSH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return "timeout", f"push exceeded {PUSH_TIMEOUT_S}s"
    if out.returncode == 0:
        return "pushed", ""
    lines = [line.strip() for line in (out.stderr or "").splitlines() if line.strip()]
    refusal = next((line for line in lines if "rejected" in line), None)
    detail = (refusal or (lines[-1] if lines else f"git push exited {out.returncode}"))[:300]
    return ("rejected" if refusal else "error"), detail


def _ls_remote(repo: str, ref: str) -> str:
    """The sha origin names for ``ref``; '' when absent or unreadable."""
    out = _git(repo, "ls-remote", "origin", ref)
    if out.returncode != 0:
        return ""
    for line in out.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[1].strip() == ref:
            return parts[0].strip()
    return ""


def _outgoing_patch(repo: str, branch: str) -> "bytes | None":
    """``git log -p`` of the commits origin lacks; None on any failure."""
    try:
        out = subprocess.run(
            ["git", "-C", repo, "log", "-p", "--no-color", "--no-ext-diff",
             f"{TRUNK_REF}..refs/heads/{branch}"],
            capture_output=True, timeout=CHECK_TIMEOUT_S,
        )
    except Exception:
        return None
    return out.stdout if out.returncode == 0 else None


def _run_gate(command: "list[str]", patch: bytes, cwd: str, timeout: float) -> "tuple[int, str]":
    """One pre-push gate over the outgoing patch: its exit code and a short error head."""
    try:
        out = subprocess.run(command, input=patch, capture_output=True, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout:.0f}s"
    except OSError as exc:
        return 127, f"{type(exc).__name__}: {exc}"
    return out.returncode, (out.stderr or b"").decode("utf-8", "replace")[:300]


def publish(path: str, ctx: ReapContext) -> "dict[str, object]":
    """The supervised pass's publication of one worktree — never called by a throttled
    pass. Commits the uncommitted edits (modified and untracked files, never ignored),
    runs the pre-push gates over the outgoing range (org neutrality always; the machine's
    secrets seam when configured — unset or failing refuses), pushes
    ``refs/heads/<branch>:refs/heads/backup/<branch>`` to origin and reads the ref back.
    Returns the outcome-row fields only when the remote ref equals the local head;
    raises ``RemovalRefused`` with the reason on every refusal."""
    entries = list_worktrees()
    entry = _find_entry(path, entries)
    if entry is None or not entry.branch:
        raise RemovalRefused(f"{path} is not a linked branch worktree")
    repo = entries[0].path
    branch = _short(entry.branch)
    override = _override_for(entry.path)
    if override is None or not override.allow_publish:
        raise RemovalRefused("publication not allowed for this path")
    seam = secrets_check_command()
    if seam is None:
        raise RemovalRefused("secrets check not configured for this machine")
    inventory = status_inventory(entry.path)
    if inventory is None:
        raise RemovalRefused("git status unreadable")
    if inventory.uncommitted or inventory.untracked:
        _git_checked(entry.path, "add", "-A")
        _git_checked(entry.path, "commit", "-m", PUBLISH_COMMIT_MESSAGE)
    head = _git_checked(entry.path, "rev-parse", "HEAD").strip()
    patch = _outgoing_patch(entry.path, branch)
    if patch is None:
        raise RemovalRefused("the outgoing range could not be read")
    checker = os.path.join(REPO_ROOT, CHECKER_RELPATH)
    code, detail = _run_gate([sys.executable or "python3", checker, "-"],
                             patch, entry.path, CHECK_TIMEOUT_S)
    if code != 0:
        raise RemovalRefused("org-neutral gate failed" if code == 1 else f"checker error: {detail}")
    code, detail = _run_gate(shlex.split(seam), patch, entry.path, CHECK_TIMEOUT_S)
    if code != 0:
        raise RemovalRefused(f"secrets gate failed ({code}): {detail or 'no output'}")
    outcome, push_detail = _push_refspec(
        entry.path, f"refs/heads/{branch}:{BACKUP_REF_PREFIX}{branch}")
    if outcome != "pushed":
        raise RemovalRefused(f"backup push {outcome}: {push_detail}")
    read_back = _ls_remote(entry.path, f"{BACKUP_REF_PREFIX}{branch}")
    if read_back != head:
        raise RemovalRefused(f"read-back {read_back or 'absent'} != local head {head}")
    return {"checks": ["org-neutral", "secrets"], "push_sha": head, "read_back_sha": read_back}


def _du_size(path: str) -> "int | None":
    """``du -sx -B1`` of the worktree: one filesystem, allocated bytes; None on failure."""
    try:
        out = subprocess.run(["du", "-sx", "-B1", path], capture_output=True, text=True,
                             timeout=DU_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    first = out.stdout.split("\t", 1)[0].strip()
    return int(first) if first.isdigit() else None


def _unlanded_commits(path: str) -> "list[dict[str, str]]":
    """The commits origin lacks, with their messages; [] when git cannot answer."""
    out = _git(path, "log", "--pretty=format:%H%x00%s", f"{TRUNK_REF}..HEAD")
    if out.returncode != 0:
        return []
    commits: "list[dict[str, str]]" = []
    for line in out.stdout.splitlines():
        if "\x00" not in line:
            continue
        sha, message = line.split("\x00", 1)
        commits.append({"sha": sha, "message": message})
    return commits


def _branch_still_points(repo: str, branch: "str | None", head: "str | None") -> bool:
    """True when refs/heads/<branch> exists and names ``head``; False when it cannot be
    proven (no branch, no head, an unreadable ref or a moved one)."""
    if not branch or not head:
        return False
    try:
        return _git_checked(repo, "rev-parse", "--verify",
                            f"refs/heads/{branch}").strip() == head
    except Exception:
        return False


def _already_gone_row(path: str, entries: "list[WorktreeInfo]",
                      entry: "WorktreeInfo | None") -> "dict[str, object]":
    branch = _short(entry.branch) if (entry is not None and entry.branch) else None
    head = entry.head if entry is not None else None
    return {
        "path": path, "present": False, "verdict": "already-gone",
        "reason": "already gone", "size_bytes": None,
        "branch": branch, "head": head,
        "branch_still_points": _branch_still_points(entries[0].path, branch, head)
        if entries else False,
        "unlanded": [], "uncommitted": [], "untracked": [], "ignored": [],
    }


def worktree_detail(path: str, ctx: ReapContext) -> "dict[str, object]":
    """One detail row of the supervised listing. A present worktree carries the module's
    verdict and reason, its size (``du -sx -B1``, never taken inside a mount), branch,
    head sha, the unlanded commits with their messages and the three inventories. A path
    absent from the filesystem is an already-gone row with its branch, head sha and
    whether refs/heads/<branch> still points there — never an error."""
    entries = list_worktrees()
    entry = _find_entry(path, entries)
    if entry is None or not os.path.isdir(entry.path):
        return _already_gone_row(path, entries, entry)
    repo = entries[0].path
    roots = temp_roots()
    try:
        verdict = _evaluate(entry, ctx, roots, repo)
    except Exception as exc:
        verdict = Verdict(entry.path, KEEP, f"error: {type(exc).__name__}: {exc}")
    inventory = status_inventory(entry.path)
    facts: "TreeFacts | None" = None
    try:
        facts = walk_facts(entry.path)
    except OSError:
        facts = None
    size = _du_size(entry.path) if (facts is not None and facts.mount_inside is None) else None
    branch = _short(entry.branch) if entry.branch else None
    return {
        "path": path, "present": True, "verdict": verdict.action, "reason": verdict.reason,
        "size_bytes": size, "branch": branch, "head": entry.head,
        "unlanded": _unlanded_commits(entry.path) if branch else [],
        "uncommitted": inventory.uncommitted if inventory else [],
        "untracked": inventory.untracked if inventory else [],
        "ignored": inventory.ignored if inventory else [],
    }


def _landed_answer(
    entry: WorktreeInfo, ctx: ReapContext, repo: str, branch: str,
) -> None:
    """The landed kind under supervision: the same rule as the unattended pass —
    the branch is recorded, then the worktree goes unforced, then ``git branch -D``."""
    _record_reaped_branch(ctx, branch, entry.head, entry.path)
    _git_checked(repo, "worktree", "remove", entry.path)
    _git_checked(repo, "branch", "-D", branch)


def apply_answer(
    path: str, answer: "dict[str, object] | None", ctx: ReapContext,
) -> "dict[str, object]":
    """One recorded answer drives one outcome row (the supervised pass; a recorded answer
    replaces the throttle as the trigger, the clause set is the same and the overrides
    file carries the recorded allowances). ``keep`` records the refusal reason,
    ``remove``/``remove-publish`` re-judge before anything is pushed or removed, and a
    path that is already gone is a branch-intact outcome, never an error."""
    row: "dict[str, object]" = {
        "path": path, "action": "keep", "verdict": KEEP, "refusal": None,
        "checks": [], "push_sha": None, "read_back_sha": None,
        "branch": None, "head": None, "branch_intact": None,
    }
    entries = list_worktrees()
    entry = _find_entry(path, entries)
    if entry is None:
        return {**row, "refusal": "not a registered worktree"}
    if entry.branch == MAIN_BRANCH_REF:
        return {**row, "refusal": "on branch main"}
    if not os.path.isdir(entry.path):
        gone = _already_gone_row(path, entries, entry)
        return {**row, "action": "already-gone", "verdict": "already-gone",
                "refusal": None, "branch": gone["branch"], "head": gone["head"],
                "branch_intact": gone["branch_still_points"]}
    if answer is None:
        return {**row, "refusal": "no recorded answer"}
    action = answer.get("action")
    if action not in ("keep", "remove", "remove-publish"):
        return {**row, "refusal": f"unknown action {action!r}"}
    if action == "keep":
        reason = answer.get("reason")
        return {**row, "action": "keep",
                "refusal": reason if isinstance(reason, str) and reason else "kept by recorded answer"}
    repo = entries[0].path
    branch = _short(entry.branch) if entry.branch else None
    try:
        ahead = unlanded_count(repo, entry.branch) if entry.branch else 0
    except Exception as exc:  # noqa: BLE001 — an unreadable range is a refusal row
        return {**row, "refusal": f"unlanded count failed: {type(exc).__name__}: {exc}"}
    verdict = None
    if branch and ahead:
        verdict = _judge_unlanded(entry, ctx, repo, ahead, True)
        if verdict.action != REMOVE:
            return {**row, "refusal": verdict.reason}
    published: "dict[str, object]" = {}
    if action == "remove-publish":
        try:
            published = publish(entry.path, ctx)
        except RemovalRefused as exc:
            return {**row, "refusal": str(exc)}
        except Exception as exc:  # noqa: BLE001 — a failed gate is a refusal row, never a crash
            return {**row, "refusal": f"publication failed: {type(exc).__name__}: {exc}"}
    head = entry.head
    try:
        if branch:
            head = _git_checked(repo, "rev-parse", f"refs/heads/{branch}").strip()
        if branch and ahead == 0:
            _landed_answer(entry, ctx, repo, branch)
        else:
            _git_checked(repo, "worktree", "remove", entry.path)
    except Exception as exc:  # noqa: BLE001 — ditto: the removal itself
        return {**row, "refusal": f"removal failed: {type(exc).__name__}: {exc}"}
    intact = _branch_still_points(repo, branch, head) if branch else None
    row = {
        **row,
        "action": "removed-published" if action == "remove-publish" else "removed",
        "verdict": verdict.action if verdict is not None else REMOVE,
        "checks": published.get("checks", []),
        "push_sha": published.get("push_sha"),
        "read_back_sha": published.get("read_back_sha"),
        "branch": branch, "head": head, "branch_intact": intact,
    }
    return row


def upkeep(ctx: ReapContext) -> "list[str]":
    worktrees = list_worktrees()
    if not worktrees:
        return []
    return backup_push(worktrees[0].path, ctx)


def summary(verdicts: "list[Verdict]") -> "str | None":
    notices = []
    stale = sum(1 for v in verdicts if v.report)
    if stale:
        notices.append(
            f"git-worktrees: {stale} branch worktree(s) older than {REPORT_AGE_HOURS / 24:.0f} days hold "
            "unlanded commits or local changes and are kept; list them with "
            "`python3 scripts/hook-reaper.py --dry-run --only git-worktrees`"
        )
    unbacked = sum(1 for v in verdicts if UNBACKED_TAG in v.tags)
    if unbacked:
        notices.append(
            f"git-worktrees: {unbacked} worktree branch(es) hold commits origin lacks; the turn-end backup "
            "pushes them, see reaper/branch-backup.jsonl for what it could not, or list with "
            "`python3 scripts/hook-reaper.py --upkeep-only --dry-run --only git-worktrees`"
        )
    return "\n".join(notices) or None
