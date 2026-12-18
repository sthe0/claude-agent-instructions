"""Look for new files, active transcripts, pending reads and a rotating cold sample."""
from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from agentctl.cost import default_log
from lib import config_root

HOT_SECONDS = 3600
SHARDS = 12


@dataclass(frozen=True)
class Source:
    path: Path
    kind: str
    owner: str = ""

    @property
    def key(self):
        return hashlib.sha256(os.fsencode(self.path)).hexdigest()[:32]


def ledgers():
    for path in sorted((config_root.telemetry_dir() / "meter").glob("activity-????????.jsonl")):
        yield Source(path, "activity")
    yield Source(default_log(), "spawn")
    yield Source(default_log().with_name("claude-task-quality.jsonl"), "quality")
    yield Source(config_root.agentctl_judge_ledger_log(), "judge")
    yield Source(config_root.agentctl_gate_log(), "gate")
    yield Source(config_root.decision_log(), "decision")


def _entries(path):
    try:
        if path.is_symlink():
            return
        with os.scandir(path) as entries:
            yield from entries
    except (FileNotFoundError, NotADirectoryError):
        return


def _selected(row, cut, shard):
    # Nearby inodes often share the same disk read. Keep them in one cold batch.
    # Hashing the path instead amplified cold metadata reads on a busy machine.
    return (row is None or row["pending"] is not None or row["mtime"] >= cut
            or (row["ino"] // 256) % SHARDS == shard)


def suite_root():
    """Find the common Git directory without running Git in the collector."""
    dotgit = Path(__file__).resolve().parents[4] / ".git"
    if dotgit.is_dir():
        return dotgit / "suite-gate"
    if dotgit.is_file():
        gitdir = dotgit.read_text().strip().removeprefix("gitdir: ")
        admin = dotgit.parent / gitdir
        return (admin / (admin / "commondir").read_text().strip()).resolve() / "suite-gate"
    return None


def candidates(known, now, shard, budget):
    yield from ledgers()
    shared = suite_root() if not os.environ.get("PYTEST_CURRENT_TEST") else None
    if shared:
        for folder in (shared, shared / "baseline"):
            for item in _entries(folder):
                if item.name.endswith(".json") and item.is_file(follow_symlinks=False):
                    yield Source(Path(item.path), "suite")
    cut = int((now - HOT_SECONDS) * 1e9)
    # Scope is the working profile. Do not follow project links into another profile.
    for project in _entries(config_root.agent_home() / "projects"):
        budget.check()
        if not project.is_dir(follow_symlinks=False):
            continue
        for item in _entries(Path(project.path)):
            budget.check()
            if item.name.endswith(".jsonl") and item.is_file(follow_symlinks=False):
                src = Source(Path(item.path), "transcript", item.name[:-6])
                if src.owner in budget.active or _selected(known.get(src.key), cut, shard):
                    yield src
            elif item.is_dir(follow_symlinks=False):
                owner = item.name
                key = Source(Path(item.path + ".jsonl"), "transcript").key
                parent = known.get(key)
                if owner not in budget.active and not _selected(parent, cut, shard):
                    continue
                for child in _entries(Path(item.path) / "subagents"):
                    budget.check()
                    if child.name.endswith(".jsonl") and child.is_file(follow_symlinks=False):
                        src = Source(Path(child.path), "subagent", owner)
                        # Revisit a cold family together. For hot or orphaned directories,
                        # discover new children immediately and rotate the old ones.
                        cold_family = parent is not None and parent["mtime"] < cut and owner not in budget.active
                        if cold_family or _selected(known.get(src.key), cut, shard):
                            yield src


def metadata(source):
    try:
        info = source.path.stat(follow_symlinks=False)
        return info if stat.S_ISREG(info.st_mode) else None
    except FileNotFoundError:
        return None
