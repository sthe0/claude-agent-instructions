#!/usr/bin/env python3
"""Audit memory leaves: orphans, broken index entries, stale leaves, frontmatter sanity.

Default target: global memory at ~/claude-agent-instructions/memory-global/.
Use --project DIR to audit a project's <DIR>/.claude/agent-memory/ tree
instead.

Informational only — exits 0 even when problems are found. The output is
candidates for human review, not violations to gate commits on. Memory
quality (is this lesson worth keeping?) is judgment, not code.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

import memory_dates
from lib import principle_provenance as pp

REPO_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_FRONTMATTER = ("name", "description", "type")
VALID_TYPES = ("user", "feedback", "project", "reference")

LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---", re.DOTALL)


def parse_frontmatter(text: str) -> dict[str, str] | None:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return None
    block = m.group(1)
    out: dict[str, str] = {}
    for line in block.splitlines():
        if not line.strip() or line[:1].isspace():
            continue
        if ":" not in line:
            continue
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip().strip("'").strip('"')
    return out


def list_leaf_files(memory_dir: Path) -> list[Path]:
    # Project memory may place leaves directly under the root, alongside sub-indexes.
    return sorted(p for p in memory_dir.rglob("*.md") if p.name != "MEMORY.md" and p.is_file())


def indexed_targets(memory_dir: Path) -> set[Path]:
    """Walk the reachable local index graph once, retaining broken links for reporting."""
    root = memory_dir.resolve()
    todo = [root / "MEMORY.md"]
    seen: set[Path] = set()
    out: set[Path] = set()
    while todo:
        index = todo.pop().resolve()
        if index in seen or not index.is_relative_to(root) or not index.is_file():
            continue
        seen.add(index)
        body = re.sub(r"<!--.*?-->|^```.*?^```[^\n]*", "", index.read_text(encoding="utf-8"),
                      flags=re.DOTALL | re.MULTILINE)
        for m in LINK_RE.finditer(body):
            target = m.group(1).split("#", 1)[0]
            if (not target.endswith(".md") or "<" in target or
                    target.startswith(("http:", "https:", "mailto:", "/", "~", "$"))):
                continue
            ref = (index.parent / target).resolve()
            if not ref.is_relative_to(root):
                continue
            if ref.name == "MEMORY.md" and ref.is_file():
                todo.append(ref)
            else:
                out.add(ref)
    return out


def audit_memory(memory_dir: Path, stale_days: int, label: str,
                 do_orphans: bool, do_frontmatter: bool, do_stale: bool, do_broken: bool) -> None:
    if not memory_dir.is_dir():
        print(f"memory-audit: skip {label} — directory not found: {memory_dir}")
        return

    memory_dir = memory_dir.resolve()
    leaves = list_leaf_files(memory_dir)
    indexed = indexed_targets(memory_dir)
    print(f"memory-audit: {label}  ({memory_dir})")
    print(f"  leaves on disk: {len(leaves)}   indexed entries: {len(indexed)}")

    if do_broken:
        broken = sorted(p for p in indexed if not p.exists())
        if broken:
            print(f"  BROKEN index entries (MEMORY.md → missing file): {len(broken)}")
            for p in broken:
                try:
                    rel = p.relative_to(memory_dir)
                except ValueError:
                    rel = p
                print(f"    {rel}")

    if do_orphans:
        orphans = [p for p in leaves if p.resolve() not in indexed
                   and not pp.index_exempt(p.relative_to(memory_dir))]
        if orphans:
            print(f"  ORPHAN leaves (on disk, not in MEMORY.md): {len(orphans)}")
            for p in orphans:
                rel = p.relative_to(memory_dir)
                print(f"    {rel}")

    if do_frontmatter:
        bad: list[tuple[Path, list[str]]] = []
        for p in leaves:
            text = p.read_text(encoding="utf-8")
            fm = parse_frontmatter(text)
            problems: list[str] = []
            if fm is None:
                problems.append("no frontmatter")
            else:
                problems.extend(memory_dates.validate_temporal(FRONTMATTER_RE.match(text).group(1), require=True))
                for field in REQUIRED_FRONTMATTER:
                    if field not in fm or not fm[field]:
                        problems.append(f"missing '{field}'")
                t = fm.get("type")
                if t and t not in VALID_TYPES:
                    problems.append(f"unknown type {t!r}")
            if problems:
                bad.append((p, problems))
        if bad:
            print(f"  FRONTMATTER issues: {len(bad)}")
            for p, problems in bad:
                rel = p.relative_to(memory_dir)
                print(f"    {rel}  ({', '.join(problems)})")

    if do_stale:
        today = dt.date.today()
        stale: list[tuple[int, Path]] = []
        ages: list[int] = []
        for p in leaves:
            fm = parse_frontmatter(p.read_text(encoding="utf-8")) or {}
            checked = memory_dates.parse_iso(fm.get("last_verified", ""))
            if checked is None or checked > today:
                print(f"  CHECK NEEDED (missing, unknown or invalid last_verified): {p.relative_to(memory_dir)}")
                continue
            age_days = (today - checked).days
            ages.append(age_days)
            if age_days > stale_days:
                stale.append((age_days, p))
        if ages:
            ages.sort()
            median = ages[len(ages) // 2]
            print(f"  age (days):  median={median}  max={max(ages)}")
        if stale:
            print(f"  REVIEW candidates (last_verified > {stale_days}d ago): {len(stale)}")
            for age, p in sorted(stale, key=lambda x: (-x[0], x[1])):
                print(f"    {age:>4}d  {p.relative_to(memory_dir)}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--project", type=Path, help="audit <DIR>/.claude/agent-memory/ instead of global memory")
    p.add_argument("--stale-days", type=int, default=180, help="staleness threshold in days (default: 180)")
    p.add_argument("--orphans-only", action="store_true")
    p.add_argument("--frontmatter-only", action="store_true")
    p.add_argument("--stale-only", action="store_true")
    args = p.parse_args(argv)

    do_orphans = do_frontmatter = do_stale = do_broken = True
    if args.orphans_only:
        do_frontmatter = do_stale = False
    if args.frontmatter_only:
        do_orphans = do_stale = False
    if args.stale_only:
        do_orphans = do_frontmatter = False
    # `do_broken` always runs unless explicitly suppressed (only frontmatter / stale).
    if args.frontmatter_only or args.stale_only:
        do_broken = False

    if args.project:
        memory_dir = args.project / ".claude" / "agent-memory"
        label = f"project memory ({args.project.name})"
    else:
        memory_dir = REPO_ROOT / "memory-global"
        label = "global memory"

    audit_memory(memory_dir, args.stale_days, label, do_orphans, do_frontmatter, do_stale, do_broken)
    return 0


if __name__ == "__main__":
    sys.exit(main())
