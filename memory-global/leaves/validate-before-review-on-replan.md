---
name: validate-before-review-on-replan
description: Validate a replan candidate against the engine's submission requirements BEFORE binding any review to it — a recorded pass binds the digest, so post-pass form fixes invalidate it and burn review rounds on form
type: feedback
created: 2026-12-11
last_verified: 2026-12-11
---

**Why:** On a 2026-12-11 ticket replan a stage block spliced into an approved plan was drafted from the visible fields of earlier stages but omitted the engine's submission schema (missing `knowledge`, an element-less `depends_on` edge needing `[[stage.supplies]]`, probe conditions without their observed-result halves, a principle `source` naming a leaf that did not exist). The omission surfaced only at `replan`, AFTER a thinker pass had been recorded against the defective version — fixing the four form fields changed the plan digest, unbound the pass, and the next replan blocked on the spent review-round budget (12/5). Review rounds burned on form, not substance; the substance had passed twice.

**How to apply:** Before recording a `plan-review` or spawning a reviewer for a replan candidate, run the candidate through the engine's submission validation first (a `replan --plan <file>` / `submit-plan` attempt, treating its `problems` list as the pre-review checklist), fix every form gap it names, and only then freeze the bytes and bind the review. Treat the submission requirements as a deterministic checklist while drafting a new stage block — the required fields are visible on every existing stage of the plan being extended (`knowledge`, `[[stage.supplies]]` with `on`/`element`/`artifact`, conditions each ending in a full `[probe: cmd => result]` / `[probe-revised: cmd => result; was: premise]` / `[means: stage N]` / `[risk: reason]`, and `[stage.principle].source` naming an existing leaf). The rule part — "digest-binding means validate-then-freeze-then-review, never review-then-fix" — is decidable; the perception part (drafting complete stage prose) stays with the model.

See also the sibling lesson from the same fix round: `review-ladder-walk-verification` (project memory of the affected repo).
