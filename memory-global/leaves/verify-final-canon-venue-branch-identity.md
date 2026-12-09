---
name: verify-final-canon-venue-branch-identity
description: agentctl verify-final re-runs stages in the at-final venue; repo_root is the shared canon checkout whose main can carry other sessions' unpushed commits, and the on-branch fallback reads a remote-tracking ref the landing itself deletes — post-landing a branch-identity leg must attest recorded-tip containment or run in the delivery venue
type: reference
created: 2026-12-09
last_verified: 2026-12-09
---

**Difficulty removed:** a verify-final where every content check is green (all batteries, all def-greps, clean tree, recorded-sha audit) still fails stages on the branch-identity leg — burned a full diagnose cycle to find the venue, not the content, was wrong (planview-redesign, 2026-12-09: stages 2–5 failed on 123/105/86/512 green batteries).

**Facts (proven, not assumed):**

- verify-final resolves each stage's re-run venue from `criterion.verify_venue_at_final or criterion.verify_venue` (`scripts/agentctl/state.py` `resolve_final_check_venue`); `repo_root` **always** means the canonical checkout, shared across all sessions — the first line to read in a failing verify-final stage log is its `venue:` header.
- Canon's `main` can be `[ahead N]` of `origin/main` with **other sessions' unpushed local commits** during concurrent-landing windows (here: foreign fd1f6570 fast-forward-merged locally at 00:22 while remote main = ba3bc23e). Then `git merge-base --is-ancestor HEAD origin/main` is false in canon **even though our own landing is intact** (delivered tip ∈ origin/main, confirmed via ls-remote) — checkout position is not landing truth.
- The on-branch fallback arm of the two-arm branch-identity block reads `origin/<branch>` — a remote-tracking ref the landing push itself deletes — so post-landing that arm is structurally dead everywhere, and the whole leg pins to whichever checkout the at-final venue resolved to.
- The delivery worktree is a linked worktree of canon (shared git dir/refs): the landed arm holds there when HEAD = the delivered tip and the tree is clean.

**Rule:** after a landing, a branch-identity leg must attest **recorded-tip containment** (`git merge-base --is-ancestor <recorded tip> origin/main` — a git-dir fact, decidable at any checkout position, what stage-6-style recorded-sha audits do) or the stage's `verify_venue_at_final` must be `"delivery"`. The README's default at-final shape (`repo_root`) targets plans whose landing removes the worktree; when the delivery worktree survives and canon is checkout-polluted by a concurrent session, `"delivery"` is the documented escape — the stage verify commands stay byte-identical, only the venue field moves (that keeps the replan refinement-scoped and the coverage story "carried by construction").

**Rule of thumb:** when verify-final fails a stage whose pytest/grep legs are green in the same log, read the log's `venue:` line before touching any command — the divergence is venue/checkout truth, not delivered content.
