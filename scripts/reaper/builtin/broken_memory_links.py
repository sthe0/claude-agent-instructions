"""Reaper `broken-memory-links`: symlinks whose target is gone, under the auto-memory roots.

Difficulty removed: every project's ``memory/`` tree is a web of relative symlinks between
leaves (an index names a leaf, a leaf names its schema), and a leaf moved or renamed leaves
the links behind as dangling pointers that no tool ever reports — until a session follows one
and reads a hole where the fact should be. The daily sweep found them with ``find -xtype l``
and deleted them on a grace schedule; that rule lives here now, as a reaper of the one runner.

Candidates are symlinks whose target is missing, found under the auto-memory roots
(``config_root.projects_roots()``: the agent root's ``projects`` and the harness root's
``projects``), walking only inside ``*/memory/*`` subtrees — a link anywhere else in a
transcript tree is not this reaper's to judge — never following a symlink (a link to a
directory is not entered, a link's target is never read through).

An entry is removed only when every clause holds (the first that fails keeps it, with its
slug as the verdict's ``reason`` tag):

* ``not-a-symlink`` — it is a symlink by its own ``lstat`` (a real file that took the link's
  place is kept);
* ``foreign-owner`` — owned by this uid;
* ``target-appeared`` — the target is missing at judge time: ``readlink``, then ``stat`` of
  the resolved target raises ``ENOENT``. Any other ``OSError`` while reading the target keeps
  with ``os-error``;
* ``pending-grace`` — a first-seen-broken time is recorded per path and the link is kept until
  ``grace_days`` (an integer of at least 1, from ``[params.broken-memory-links] grace_days``
  of the opt-in file or ``--param broken-memory-links.grace_days=N``, default 3) have passed
  since it was first seen broken.

The first-seen state rides the runner's kept snapshot: ``snapshot_extra`` returns the full
``first_seen`` map (path -> epoch), the runner merges it into ``<agent home>/reaper/kept/
broken-memory-links.json`` each live pass, and the next pass reads it back and carries
forward the entries of the links that are still broken, stamping new candidates ``ctx.now``.
A pass with no prior ``first_seen`` (the first live pass) seeds the map from the sweep's own
``pending.tsv`` (``<state>/agent-hygiene-sweep/pending.tsv``, category ``A1`` rows) when that
file exists, so no link is removed earlier than the sweep would have removed it. Entries of
links that healed, or that fail a clause, are dropped — a link that returns to candidacy
starts its grace again, never earlier than the schedule.

Removal is opt-in: ``broken-memory-links = true`` in ``<agent home>/reaper/opt-in.toml``.
Without it a live pass keeps every candidate it would remove (``opt-in-off-would-remove``)
and ``remove()`` refuses; a dry run still shows them as ``REMOVE``. ``remove()`` re-judges
every clause — inside a ``*/memory/*`` subtree of a root (``outside-memory``), still a
symlink, still this uid, target still missing, grace still passed — immediately before
unlinking the link itself through its parent's directory fd (never following the link, and
never following a symlink swapped in for the name).

The residue is a few bytes per link; this reaper declares no pressure paths.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from lib import config_root
from reaper import liveness, opt_in
from reaper.contract import KEEP, REMOVE, ReapContext, RemovalRefused, Verdict

NAME = "broken-memory-links"
THROTTLE_HOURS = 24.0
GRACE_KEY = "grace_days"
GRACE_DEFAULT_DAYS = 3
GRACE_FLOOR_DAYS = 1
MEMORY_DIR = "memory"
SEED_CATEGORY = "A1"
FIRST_SEEN_KEY = "first_seen"

NOT_A_SYMLINK = "not-a-symlink"
FOREIGN_OWNER = "foreign-owner"
TARGET_APPEARED = "target-appeared"
PENDING_GRACE = "pending-grace"
OUTSIDE_MEMORY = "outside-memory"
GRACE_UNSET = "grace-unset"
GRACE_BELOW_FLOOR = "grace-below-floor"
OPT_IN_OFF = "opt-in-off-would-remove"

# The sweep's pending ledger, read once to seed first-seen state (tests point this elsewhere).
PENDING_SEED_FILE: "str | None" = None


def _pending_seed_path() -> Path:
    if PENDING_SEED_FILE is not None:
        return Path(PENDING_SEED_FILE)
    xdg = os.environ.get("XDG_STATE_HOME")
    state = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "state"
    return state / "agent-hygiene-sweep" / "pending.tsv"


def _kept_file() -> Path:
    """This reaper's own kept snapshot, where the runner merges ``first_seen`` each live pass."""
    return config_root.agent_home() / "reaper" / "kept" / f"{NAME}.json"


def _grace(ctx: ReapContext) -> "tuple[float | None, str | None]":
    """``(seconds, None)`` or ``(None, slug)``: the grace of this pass, never below the floor."""
    value = ctx.params.get(NAME, {}).get(GRACE_KEY)
    if value is None:
        return float(GRACE_DEFAULT_DAYS) * 86400.0, None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        return None, GRACE_UNSET
    if value < GRACE_FLOOR_DAYS:
        return None, GRACE_BELOW_FLOOR
    return float(value) * 86400.0, None


def _previous_first_seen() -> "tuple[dict[str, float], bool]":
    """``(map, had_state)``: the previous live pass's first-seen map, and whether there was one.

    ``had_state`` is False only when no snapshot of this reaper has ever been written — that is
    the first live pass, the one that seeds from the sweep's pending ledger."""
    try:
        data = json.loads(_kept_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, False
    if not isinstance(data, dict) or data.get("reaper") != NAME:
        return {}, False
    first = data.get(FIRST_SEEN_KEY)
    if not isinstance(first, dict):
        return {}, False
    carried = {str(path): float(epoch) for path, epoch in first.items()
               if isinstance(path, str) and isinstance(epoch, (int, float)) and not isinstance(epoch, bool)}
    return carried, True


def _seed_first_seen() -> "dict[str, float]":
    """First-seen epochs from the sweep's pending.tsv (category ``A1`` rows); {} when it is gone."""
    try:
        lines = _pending_seed_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    seeded: "dict[str, float]" = {}
    for line in lines:
        path, _, rest = line.partition("\t")
        epoch_text, _, category = rest.partition("\t")
        if category.strip() != SEED_CATEGORY:
            continue
        try:
            seeded[path.strip()] = float(epoch_text.strip())
        except ValueError:
            continue
    return seeded


def _walk_links(top: str) -> "Iterator[str]":
    """Every symlink under ``top``, ``lstat``-only: no symlink entered, no other filesystem."""
    try:
        top_stat = os.lstat(top)
    except OSError:
        return
    if not stat.S_ISDIR(top_stat.st_mode):
        return
    dev = top_stat.st_dev
    pending = [top]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        child = os.lstat(entry.path)
                    except OSError:
                        continue
                    if stat.S_ISLNK(child.st_mode):
                        yield entry.path
                    elif stat.S_ISDIR(child.st_mode) and child.st_dev == dev:
                        pending.append(entry.path)
        except OSError:
            continue


def _candidates() -> "Iterator[str]":
    for root in config_root.projects_roots():
        try:
            projects = sorted(os.listdir(root))
        except OSError:
            continue
        for project in projects:
            yield from _walk_links(os.path.join(root, project, MEMORY_DIR))


def _inside_memory(path: str) -> bool:
    """``path`` sits inside a ``<root>/<project>/memory`` subtree of one of the roots."""
    for root in config_root.projects_roots():
        try:
            parts = Path(path).relative_to(root).parts
        except ValueError:
            continue
        if len(parts) >= 2 and parts[1] == MEMORY_DIR:
            return True
    return False


def _target_missing(path: str) -> "bool | None":
    """True when the link's target is gone, False when it exists, None when it cannot be told."""
    try:
        target = os.readlink(path)
    except OSError:
        return None
    resolved = target if os.path.isabs(target) else os.path.join(os.path.dirname(path), target)
    try:
        os.stat(resolved)
    except FileNotFoundError:
        return True
    except OSError:
        return None
    return False


def _keep(path: str, slug: str, detail: str, size: int = 0) -> Verdict:
    return Verdict(path, KEEP, f"{slug}: {detail}", size=size, tags=(f"reason={slug}",))


def _known_first_seen() -> "dict[str, float]":
    """The carried first-seen epochs: the previous pass's map, or the seed on the first pass."""
    previous, had_state = _previous_first_seen()
    return previous if had_state else _seed_first_seen()


def _verdict(path: str, ctx: ReapContext, grace_s: float, known: "dict[str, float]", enabled: bool) -> Verdict:
    try:
        top = os.lstat(path)
        size = top.st_blocks * liveness.BLOCK_BYTES
        if not stat.S_ISLNK(top.st_mode):
            return _keep(path, NOT_A_SYMLINK, "a real entry took the link's place", size)
        if top.st_uid != os.getuid():
            return _keep(path, FOREIGN_OWNER, f"owned by uid {top.st_uid}, not {os.getuid()}", size)
        missing = _target_missing(path)
        if missing is None:
            return _keep(path, liveness.OS_ERROR, "the link's target cannot be read", size)
        if not missing:
            return _keep(path, TARGET_APPEARED, "the link's target exists again", size)
        first_seen = known.get(path, ctx.now)
        age = ctx.now - first_seen
        if age < grace_s:
            return Verdict(
                path, KEEP, f"{PENDING_GRACE}: first seen broken {age / 86400.0:.1f}d ago, "
                f"under the {grace_s / 86400.0:.0f}d grace", size=size,
                tags=(f"reason={PENDING_GRACE}", f"{FIRST_SEEN_KEY}={first_seen}"),
            )
        if not ctx.dry_run and not enabled:
            reason = f"{OPT_IN_OFF}: a broken memory link past its grace; set {NAME} = true in the machine's reaper opt-in file to remove"
            return Verdict(path, KEEP, reason, size=size, tags=(f"reason={OPT_IN_OFF}", f"{FIRST_SEEN_KEY}={first_seen}"))
        return Verdict(path, REMOVE, "a broken memory link past its grace", size=size, tags=(f"{FIRST_SEEN_KEY}={first_seen}",))
    except OSError as exc:
        return _keep(path, liveness.OS_ERROR, f"{type(exc).__name__}: {exc}")


def scan(ctx: ReapContext) -> "list[Verdict]":
    grace_s, problem = _grace(ctx)
    known = _known_first_seen()
    enabled = opt_in.enabled(NAME)
    verdicts: "list[Verdict]" = []
    for path in _candidates():
        if problem:
            verdicts.append(_keep(path, problem, f"{GRACE_KEY} must be an integer of at least {GRACE_FLOOR_DAYS} days"))
            continue
        verdicts.append(_verdict(path, ctx, grace_s, known, enabled))
    return verdicts


def snapshot_extra(verdicts: "list[Verdict]") -> dict:
    """The full first-seen map of this pass: carried epochs of the links still broken."""
    first_seen: "dict[str, float]" = {}
    for verdict in verdicts:
        tags = dict(tag.split("=", 1) for tag in verdict.tags if "=" in tag)
        if FIRST_SEEN_KEY in tags:
            try:
                first_seen[verdict.path] = float(tags[FIRST_SEEN_KEY])
            except ValueError:
                continue
    return {FIRST_SEEN_KEY: first_seen}


def summary(verdicts: "list[Verdict]") -> "str | None":
    """One removable line, one reason line per keep slug, one first-seen count."""
    lines = [f"{NAME} roots={len(config_root.projects_roots())}"]
    removable = [v for v in verdicts if v.action == REMOVE]
    lines.append(f"{NAME} removable={len(removable)} removable_bytes={sum(v.size for v in removable)}")
    reasons: "dict[str, int]" = {}
    sizes: "dict[str, int]" = {}
    tracked = 0
    for verdict in verdicts:
        if any(tag.startswith(f"{FIRST_SEEN_KEY}=") for tag in verdict.tags):
            tracked += 1
        if verdict.action != KEEP:
            continue
        slug = next((tag[len("reason="):] for tag in verdict.tags if tag.startswith("reason=")), verdict.reason.split(":")[0])
        reasons[slug] = reasons.get(slug, 0) + 1
        sizes[slug] = sizes.get(slug, 0) + verdict.size
    for slug in sorted(reasons):
        lines.append(f"{NAME} reason={slug} count={reasons[slug]} bytes={sizes[slug]}")
    lines.append(f"{NAME} first_seen={tracked}")
    return "\n".join(lines)


def pressure_paths(ctx: ReapContext) -> "list[str]":
    return []


def remove(path: str, ctx: ReapContext) -> bool:
    if not opt_in.enabled(NAME):
        raise RemovalRefused(f"{OPT_IN_OFF}: {NAME} is not true in the machine's reaper opt-in file")
    if not _inside_memory(path):
        raise RemovalRefused(f"{OUTSIDE_MEMORY}: {path} is not inside a memory subtree of the auto-memory roots")
    grace_s, problem = _grace(ctx)
    if grace_s is None:
        raise RemovalRefused(f"{problem or GRACE_UNSET}: {GRACE_KEY} must be an integer of at least {GRACE_FLOOR_DAYS} days")
    parent = os.path.dirname(path)
    name = os.path.basename(path)
    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            top = os.lstat(name, dir_fd=parent_fd)
        except OSError as exc:
            raise RemovalRefused(f"{liveness.OS_ERROR}: {type(exc).__name__}: {exc}") from exc
        if not stat.S_ISLNK(top.st_mode):
            raise RemovalRefused(f"{NOT_A_SYMLINK}: a real entry took the link's place")
        if top.st_uid != os.getuid():
            raise RemovalRefused(f"{FOREIGN_OWNER}: owned by uid {top.st_uid}, not {os.getuid()}")
        missing = _target_missing(os.path.join(parent, name))
        if missing is None:
            raise RemovalRefused(f"{liveness.OS_ERROR}: the link's target cannot be read")
        if not missing:
            raise RemovalRefused(f"{TARGET_APPEARED}: the link's target exists again")
        first_seen = _known_first_seen().get(path)
        if first_seen is None or ctx.now - first_seen < grace_s:
            raise RemovalRefused(f"{PENDING_GRACE}: first seen broken, under the {grace_s / 86400.0:.0f}d grace")
        os.unlink(name, dir_fd=parent_fd)
        return True
    finally:
        os.close(parent_fd)