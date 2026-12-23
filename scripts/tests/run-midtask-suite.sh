#!/usr/bin/env bash
# Full mid-task suite on COMMITTED HEAD. Use the shared isolated suite
# runner, retaining the local clone for explicit overrides or unavailable
# isolation. Green exits 0. The only tolerated
# failures are the test_self_diagnose.py tests already red on main — printed,
# recorded, never silent. Run from the delivery worktree after committing:
#
#   scripts/cap-run.sh --timeout 4200 -- bash scripts/tests/run-midtask-suite.sh
set -uo pipefail

repo="$(git rev-parse --show-toplevel)" || exit 2
head="$(git rev-parse HEAD)" || exit 2
python3 - "$repo" "$head" <<'PY'
from pathlib import Path
import sys

repo = Path(sys.argv[1])
sys.path.insert(0, str(repo / "scripts"))
from agentctl.shared_pytest import midtask_suite

sys.exit(midtask_suite(repo, sys.argv[2]))
PY
rc=$?
if [[ $rc -ne 75 ]]; then
    exit "$rc"
fi

echo "mid-task suite: isolated reuse unavailable or overridden, checking committed clone" >&2
tmp=""
cleanup() { [[ -n "$tmp" ]] && rm -rf -- "$tmp"; }
trap cleanup EXIT
tmp="$(mktemp -d /tmp/midtask-suite.XXXXXX)" || exit 2

git clone --local --quiet "$repo" "$tmp/tree" || exit 2
git -C "$tmp/tree" checkout --quiet --detach "$head" || exit 2
cd "$tmp/tree" || exit 2
report="$tmp/junit.xml"

[[ "$(git -C "$repo" rev-parse HEAD)" == "$head" ]] || exit 2
python3 "$repo/scripts/lib/test_slots.py" pytest -- -n auto -q -p no:cacheprovider --junitxml="$report" scripts/tests
rc=$?
if [[ "$(git -C "$repo" rev-parse HEAD)" != "$head" ]]; then
    echo "mid-task suite unavailable: checkout changed" >&2
    exit 2
fi
if [[ $rc -eq 0 ]]; then
    echo "mid-task suite: green at $head"
    exit 0
fi
[[ $rc -eq 1 && -s "$report" ]] || exit 2

python3 - "$report" <<'PY'
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
outside, known = [], []
for case in root.iter("testcase"):
    if case.find("failure") is None and case.find("error") is None:
        continue
    name = f'{case.get("classname", "")}::{case.get("name", "")}'
    module = case.get("classname", "").split(".")
    (known if "test_self_diagnose" in module and case.find("error") is None else outside).append(name)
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
