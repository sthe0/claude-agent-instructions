#!/usr/bin/env python3
"""List open nightly pull requests from GitHub without running a debt cycle."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import textwrap


ROOT = Path(__file__).resolve().parents[2]
MOTD_LIMIT = 5
BRANCH_PREFIX = "mandate/"
BRANCH = re.compile(re.escape(BRANCH_PREFIX) + r"([1-9][0-9]*)-[0-9]{8}")
QUERY = """query($owner: String!, $repo: String!, $endCursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequests(states: OPEN, first: 100, after: $endCursor) {
      nodes { number title url state created_at: createdAt branch: headRefName
              fork: isCrossRepository draft: isDraft mergeable }
      pageInfo { hasNextPage endCursor }
    }
  }
}"""


def open_prs(repo: Path, *, timeout: int) -> list[dict]:
    """Query this checkout even when the caller is working in a different repository."""
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_PAGER="cat")
    for key in ("GH_REPO", "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    result = subprocess.run(
        ["gh", "api", "graphql", "--paginate", "-F", "owner={owner}", "-F", "repo={repo}",
         "-f", "query=" + QUERY, "--jq", ".data.repository.pullRequests.nodes"],
        cwd=repo, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout,
    )
    if result.returncode or not result.stdout.strip():
        raise ValueError("no response")
    found = {}
    # gh emits one compact JSON array per page when stdout is a pipe.
    for line in result.stdout.split("\n"):
        if not line.strip():
            continue
        page = json.loads(line)
        if not isinstance(page, list):
            raise ValueError("bad page")
        for row in page:
            branch = BRANCH.fullmatch(row["branch"])
            if not branch or row["state"] != "OPEN" or row["fork"]:
                continue
            number, url = row["number"], row["url"]
            if (type(number) is not int or number < 1 or not isinstance(row["title"], str)
                    or not isinstance(url, str) or not url.isprintable()
                    or not re.fullmatch(rf"https://[^\s]+/pull/{number}", url)):
                raise ValueError("invalid PR metadata")
            created = datetime.fromisoformat(row["created_at"])
            found[number] = dict(number=number, issue=int(branch[1]), title=row["title"],
                                 url=url, created_at=created.isoformat(), draft=row["draft"],
                                 mergeable=row["mergeable"])
    return [found[n] for n in sorted(found)]


def render(rows: list[dict], *, motd: bool) -> str:
    total = len(rows)
    if motd:
        rows = sorted(rows, key=lambda row: (row["created_at"], row["number"]), reverse=True)[:MOTD_LIMIT]
    count = f"latest {len(rows)} of {total}" if len(rows) < total else str(total)
    lines = [f"Open nightly PRs ({count})" + ("    Run nightly-prs for the full list" if motd else "")]
    width = shutil.get_terminal_size().columns
    for row in rows:
        issue = row["issue"]
        title = row["title"].removeprefix(f"Fix #{issue}: ").removeprefix("[core] ")
        title = re.sub(r"^desired:\s*", "", title, flags=re.IGNORECASE)
        # Never pass terminal control sequences or extra lines from a title to a login shell.
        title = " ".join("".join(c if c.isprintable() else " " for c in title).split())
        draft = " [draft]" if row["draft"] else ""
        conflict = " [conflict]" if row["mergeable"] == "CONFLICTING" else ""
        prefix = f"#{row['number']}  {row['created_at'][:10]}  issue #{issue}{draft}{conflict}  "
        if motd:
            title = textwrap.shorten(title, width=max(10, width - len(prefix)), placeholder="...")
        lines += [prefix + title, f"  {row['url']}"]
    return "\n".join(lines)


def show(repo: Path, as_json: bool, *, motd: bool = False) -> int:
    try:
        rows = open_prs(repo, timeout=2 if motd else 15)
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        print("Cannot read open PRs from GitHub. Check the network and gh auth status, then retry nightly-prs.",
              file=sys.stderr)
        return 1
    print(json.dumps(rows) if as_json else render(rows, motd=motd))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="print a JSON array")
    mode.add_argument("--motd", action="store_true",
                      help=f"show the {MOTD_LIMIT} newest open PRs with a two-second GitHub timeout")
    args = parser.parse_args(argv)
    return show(ROOT, args.json, motd=args.motd)


if __name__ == "__main__":
    sys.exit(main())
