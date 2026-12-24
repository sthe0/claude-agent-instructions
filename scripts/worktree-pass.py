#!/usr/bin/env python3
"""Thin supervised pass over the `git-worktrees` reaper's unlanded-worktree rule.

The unattended rule lives in ``scripts/reaper/builtin/git_worktrees.py`` and is driven by
the runner's throttle; this CLI only exposes it to a person: it lists the recorded
candidates with the module's own judgment (``list``), records the user's answers into the
machine's overrides file (``record-keep``, ``record-allow``) and drives the module's own
functions over the recorded answers (``apply``), writing one outcome row per path. It
holds no removal logic of its own: every verdict, check, push and removal comes from the
module. No timer anywhere.

  worktree-pass.py list --paths-file F --out JSON
  worktree-pass.py record-keep --path P --reason R
  worktree-pass.py record-allow --path P [--publish] [--below-floor] [--ignored]
  worktree-pass.py apply --paths-file F --answers-file A --out JSON
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from reaper import runner  # noqa: E402
from reaper.builtin import git_worktrees as gw  # noqa: E402


def _read_paths(path: Path) -> "list[str]":
    """One absolute path per line; blank and ``#`` lines skipped."""
    out: "list[str]" = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not os.path.isabs(line):
            raise SystemExit(f"paths file: not an absolute path: {line}")
        out.append(line)
    return out


def _write_json(path: Path, rows: "list[dict[str, object]]") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _append_override(row: "dict[str, object]") -> None:
    """Append one ``[[override]]`` row to the machine's overrides file, as TOML."""
    target = gw.overrides_path()
    lines = ["", "[[override]]"]
    for key, value in row.items():
        lines.append(f"{key} = {json.dumps(value)}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _make_ctx() -> "runner.ReapContext":
    return runner.build_context(now=time.time(), dry_run=False)


def cmd_list(args: argparse.Namespace) -> int:
    ctx = _make_ctx()
    rows = [gw.worktree_detail(path, ctx) for path in _read_paths(Path(args.paths_file))]
    _write_json(Path(args.out), rows)
    return 0


def cmd_record_keep(args: argparse.Namespace) -> int:
    _append_override({"path": args.path, "keep": True, "keep_reason": args.reason})
    print(f"recorded keep: {args.path} ({args.reason})")
    return 0


def cmd_record_allow(args: argparse.Namespace) -> int:
    row: "dict[str, object]" = {"path": args.path}
    if args.publish:
        row["allow_publish"] = True
    if args.below_floor:
        row["allow_below_floor"] = True
    if args.ignored:
        row["allow_ignored"] = True
    if len(row) == 1:
        raise SystemExit("record-allow: name at least one allowance (--publish/--below-floor/--ignored)")
    _append_override(row)
    print(f"recorded allowance: {args.path} ({', '.join(k for k in row if k != 'path')})")
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    paths = _read_paths(Path(args.paths_file))
    answers_raw = json.loads(Path(args.answers_file).read_text(encoding="utf-8"))
    if not isinstance(answers_raw, list):
        raise SystemExit("answers file: expected a JSON list of {path, action} rows")
    answers = {os.path.normpath(row.get("path")): row
               for row in answers_raw if isinstance(row, dict) and isinstance(row.get("path"), str)}
    ctx = _make_ctx()
    rows = [gw.apply_answer(path, answers.get(os.path.normpath(path)), ctx) for path in paths]
    extra = sorted(set(answers) - {os.path.normpath(p) for p in paths})
    for path in extra:
        rows.append({"path": answers[path].get("path"), "action": "keep", "verdict": "keep",
                     "refusal": "answer without a recorded candidate", "checks": [],
                     "push_sha": None, "read_back_sha": None,
                     "branch": None, "head": None, "branch_intact": None})
    _write_json(Path(args.out), rows)
    return 0


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="list the recorded candidates with the module's judgment")
    p_list.add_argument("--paths-file", required=True, help="one absolute path per line")
    p_list.add_argument("--out", required=True, help="the JSON rows file (absolute path)")

    p_keep = sub.add_parser("record-keep", help="record a keep answer into the overrides file")
    p_keep.add_argument("--path", required=True, help="the worktree (absolute path)")
    p_keep.add_argument("--reason", required=True, help="why it stays")

    p_allow = sub.add_parser("record-allow", help="record an allowance into the overrides file")
    p_allow.add_argument("--path", required=True, help="the worktree (absolute path)")
    p_allow.add_argument("--publish", action="store_true", help="allow publication")
    p_allow.add_argument("--below-floor", action="store_true", help="waive the idle floor for this path")
    p_allow.add_argument("--ignored", action="store_true", help="allow non-cache ignored files for this path")

    p_apply = sub.add_parser("apply", help="drive the recorded answers through the module")
    p_apply.add_argument("--paths-file", required=True, help="one absolute path per line")
    p_apply.add_argument("--answers-file", required=True,
                         help="JSON list of {path, action: keep|remove|remove-publish}")
    p_apply.add_argument("--out", required=True, help="the outcome rows file (absolute path)")

    args = parser.parse_args(argv)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "record-keep":
        return cmd_record_keep(args)
    if args.command == "record-allow":
        return cmd_record_allow(args)
    if args.command == "apply":
        return cmd_apply(args)
    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    sys.exit(main())