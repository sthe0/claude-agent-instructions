#!/usr/bin/env bash
# Full mid-task suite on the COMMITTED branch state: a `git clone --local` of
# the current HEAD (never a `git archive` copy — it drops the .git the suite's
# git-anchored tests need and gives false failures), then the whole
# scripts/tests suite under pytest-xdist. Green exits 0; the only tolerated
# failures are the test_self_diagnose.py tests already red on main — printed,
# recorded, never silent. Run from the delivery worktree after committing:
#
#   scripts/cap-run.sh --timeout 4200 -- bash scripts/tests/run-midtask-suite.sh
set -uo pipefail

repo="$(git rev-parse --show-toplevel)"
head="$(git rev-parse HEAD)"
tmp=""
cleanup() { [[ -n "$tmp" ]] && rm -rf -- "$tmp"; }
trap cleanup EXIT
tmp="$(mktemp -d /tmp/midtask-suite.XXXXXX)"

git clone --local --quiet "$repo" "$tmp/tree"
git -C "$tmp/tree" checkout --quiet --detach "$head"
cd "$tmp/tree" || exit 1
report="$tmp/junit.xml"

python3 "$repo/scripts/lib/test_slots.py" pytest -- -n auto -q -p no:cacheprovider --junitxml="$report" scripts/tests
rc=$?
if [[ $rc -eq 0 ]]; then
    echo "mid-task suite: green at $head"
    exit 0
fi

python3 - "$report" <<'PY'
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
outside, known = [], []
for case in root.iter("testcase"):
    if case.find("failure") is None and case.find("error") is None:
        continue
    name = f'{case.get("classname", "")}::{case.get("name", "")}'
    (known if "test_self_diagnose" in name else outside).append(name)
for name in known:
    print(f"known-red on main (tolerated): {name}")
for name in outside:
    print(f"FAILURE: {name}")
sys.exit(0 if not outside and known else 1)
PY
verdict=$?
echo "mid-task suite at $head: exit $verdict" \
     "(0 = green apart from the recorded test_self_diagnose exceptions)"
exit "$verdict"
