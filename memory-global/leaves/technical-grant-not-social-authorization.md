---
name: technical-grant-not-social-authorization
guidance: "Technical access alone does not authorize a change to a shared service. Check the owner's policy and the user's authority for the specific action."
description: An IDM/ACL/dictionaries grant authorizes the API call, not the act; before mutating an owner-visible shared registry/service under the user's login, identify the owners and route through the user first.
type: feedback
created: 2026-12-16
last_modified: 2026-12-24
last_verified: 2026-12-16
---

A technical grant is not social authorization. A permission the account holds (an IDM role, a dictionaries_admin grant, an ACL, a robot's OAuth scope) answers only "can this API call succeed?" — it says nothing about "is this act sanctioned by the thing's owners?". When the target is a **shared, owner-visible object** (a dataset registry owned by a platform team's robot, a shared dashboard, a service's config) and the API attributes the change to the **user's personal login**, the grant alone never licenses the mutation: first identify who owns the object (an `owner_login` field, an ABC service, the creator history) and route the change through the user — propose it, or at minimum notify — before acting, even when the API would accept it silently.

**Why:** 2026-12-16, a benchmark-measurement ticket — to unblock a probe launch, the agent registered a new dataset version in the internal benchmarking platform's dataset registry and flipped its active version twice, from the user's login. The registry entity is owned by the platform team's service robot; the dictionaries_admin grant the user's account holds was taken as license. The registry owners noticed the changes attributed to the user's name and came to the user with alarmed questions ("why are changes being made in our registry under your login?"). The technical path was flawless (the new version was correct, the platform's dataset format migration was real); the social contract was violated — the grant authorized the call, nobody sanctioned the act.

**How to apply:** Before any mutation of a shared object not owned by the user or this project:
1. Check the object's ownership field / creator history (the registry's `owner_login`, the ABC service, past version `created_by` values). Owners all distinct from the user's login ⇒ shared object.
2. If owners are third parties, the change is a proposal to the user first — name the object, the owners, the change, and why. "The API lets me" is not the rationale; "the owners expect this class of change from their robot, not from us" is the risk to name.
3. An emergency unblock that touches the shared object still gets a same-session disclosure to the user, and the restore to the pre-work state is part of the plan, not an afterthought.

This composes with [[verify-ownership-before-shared-state-delete]] (ownership check before deleting shared state) — the same ownership question gates mutating, not only deleting. Related: [[doubt-own-snapshot]], [[effect-not-executor-classifies-substantive]].
