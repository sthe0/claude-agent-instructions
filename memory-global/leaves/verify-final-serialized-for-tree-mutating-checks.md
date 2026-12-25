---
name: verify-final-serialized-for-tree-mutating-checks
description: "When final checks mutate the same tree, prevent races. Isolate concurrent writers and run verify-final with AGENTCTL_VERIFY_FINAL_PARALLEL=1."
review_sources: [scripts/agentctl/cli_final.py, scripts/agentctl/check_cache.py, config.md]
type: feedback
created: 2026-12-22
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Serialize final checks that mutate a shared tree

Concurrent checks can race when they modify and restore the same files. For example, one check may undo another's temporary mutation before its test runs. Prefer isolated working copies when checks need exclusive access.

## Current guidance

Set `AGENTCTL_VERIFY_FINAL_PARALLEL=1` on the process running `agentctl verify-final` for each affected parent or child. Setting it inside a check is too late. The cap applies within one invocation. Other processes and parallel workers inside each check need separate coordination.

Before retrying, compare the working tree with a known pre-check snapshot. Preserve user edits and other sessions' work. Undo only changes you can attribute to the check and are authorized to revert. If ownership is unclear, keep the original and reproduce the failure in an isolated copy.

## Incident on 2026-12-22

Witness (a round-8 review-fix child session, 2026-12-22): both check logs showed interleaved ESCAPED/reddened lines for the *same* mutations, and the delivery tree was left with the m23 public-emission block deleted from `scoped.go` — restored from version control. A second witness, same day: the "serialized" rerun exported the invented name `AGENTCTL_VERIFY_FINAL_PARALLEL_MAX`, which no engine code reads, so the cap stayed at 2 and the race reproduced byte-identically — both evidence logs finalized at one nanosecond, the escape sets complementary. The invented name came from this leaf's own first edition, recorded without checking the engine source.
