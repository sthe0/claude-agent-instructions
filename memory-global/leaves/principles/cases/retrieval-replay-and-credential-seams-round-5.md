---
name: retrieval-replay-and-credential-seams-round-5
description: A re-review round on a large pull request — fixes verified only on the fresh-write path left eight fair findings on the replay and credential side paths of the same seams; a published reply claim about code behavior was never re-verified against the code.
type: reference
schema: case/v1
origin_tier: project
source_digest: sha256:8c2b0c249f29d5b4b28e3ff9a686580a19bc1d702fc30defb770f23ea8b76f0e
generalized_into: [fixes-verified-on-one-path-ship-broken-on-others]
created: 2026-12-15
last_verified: 2026-12-15
---

# Case: retrieval-replay-and-credential-seams-round-5

## Aspect

Re-review of a published iteration of a large pull request (a quota-window scoping change in a Go worker package): a fix wave whose verification had covered the fresh-write path of each guarded seam, replayed over the retry and credential legs of the same seams.

## Expected

Each fix holds on every execution path of the seam it guards — the fresh-write leg AND the retry leg (replay from a ready result or a stash), the credential legs (provider refresh, expiry check, write-back), and the error legs (Open failure, release failure); admission never wraps another guard that must run unconditionally, and never covers a write that changes no guarded material. A published reply claiming a path property ("in both cases") is re-verified against the code before publication.

## Actual

Eight fair clusters, all verified in code on merge head 10bd5845:

- A (cid 24516750): the retry path in `StoreRetrievalGroundResult` skipped `emitPublic` (scoped.go:304-312) — the masked public copy appeared only after a fresh write.
- B (cid 24656386): the retry path skipped compaction — workflow.go:739-753 replayed without the compaction leg the fresh path runs (workflow.go:830-847).
- C (cids 24516752, 24656484): `Refresh` refused credentials when no one had rotated them yet (codexhome.go:375-413) — the provider leg had no admission coverage at all.
- D (cid 24656485): admission wrapped the expiry check (model.go:263-289) — a check that must run unconditionally was deferred behind a busy window.
- E (cids 24516758, 24656482): Open failure dropped the admitted Home (cleanup left no re-entry from the stash).
- F (cid 24656483): named-field wrappers (judging.go:162, model.go:365) hid the digest probes from the worker's judging adapter.
- G (cid 24656486): write-back admission covered the unchanged token (codexhome.go:325-361) — a write changing no guarded material still consumed a window.
- H (cids 24656487, -23996775): the store condition folded the call budget (workflow.go:712-729) — one condition tied two independent budgets together.

Separately, a published round-3 reply (cid 24517353) claimed the masked copy publishes "in both cases", but the replay leg did not publish — the claim was never checked against the code it described.

## Mismatch

The review device verified each fix only on the fresh-write path: the retry, credential, and error legs of the same seams were never exercised, so eight fair defects shipped in a wave that had passed review; and a published promise was checked against the intended design, not the code. Fix semantics must be pinned per path: each seam's fix names its replay leg, credential leg, and error leg in a test before the reply is published.
