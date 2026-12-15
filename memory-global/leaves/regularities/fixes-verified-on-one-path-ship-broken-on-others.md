---
name: fixes-verified-on-one-path-ship-broken-on-others
description: A fix verified only on the execution path that produced its finding stays broken or unproven on the same seam's other paths (replay, credential, error legs) — a review that passed it verified the finding's path, not the seam.
type: reference
schema: regularity/v1
generality: 2
induced_from: [retrieval-replay-and-credential-seams-round-5]
created: 2026-12-15
last_verified: 2026-12-15
---

# Fixes verified on one path ship broken on the seam's others

## Regularity

A fix that is verified only on the execution path that produced its finding stays broken — or at best unproven — on the other execution paths of the same seam, because those paths re-enter the same code through different branches carrying their own side-effect obligations (a replay leg must repeat the publish it replays, a credential leg must still run the check that decides, an error leg must clean up what the happy path leaked). A named test written against the finding's own path passes while the others regress, so a review that passes such a fix has verified the finding's path, not the seam.

## Generality

Level 2 — ranges over fixes to code seams that execute on more than one path: a fresh-write path plus at least one replay/retry, credential, or error leg, in any reviewed codebase. Not claimed for a seam with exactly one execution path, nor for a rewrite that replaces every path of the seam at once.

## Refutation

Refuted by a fix wave verified only on its findings' paths whose later re-review finds the replay, credential, and error legs of the same seams clean (hold-out check: cluster G — an admission fix verified on the rotated write-back path while the unchanged-token path was never exercised — and cluster D — an admission wrapped around an expiry check that must run unconditionally — both fall under the claim without special-casing; recorded here as the opening line the schema asks for). The claim forces a broader form if a seam class is found whose paths are so coupled that verifying one provably verifies all; no such class observed.

## Induced from

- [[retrieval-replay-and-credential-seams-round-5]] — a review-fix wave whose eight fair re-review findings all sat on the retry, credential, and error legs of seams whose fresh-write paths had passed named tests; the same case carries the reply variant (a path promise in a published reply checked against the design intent, not the code, and reopened on the promise itself).
