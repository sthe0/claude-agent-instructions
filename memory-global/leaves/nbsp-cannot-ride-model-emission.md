---
name: nbsp-cannot-ride-model-emission
guidance: "When exact text matters, compare bytes across composition, storage and emission. Preserve required spaces and verify the actual rendered output."
description: Model emission (Write/Edit content, spawned-child returns) systematically loses specific NBSPs while transcript storage preserves them — gate witnesses are unattainable for NBSP bodies; standing rule — emission-bound publications compose plain spaces from the start
type: reference
created: 2026-12-08
last_modified: 2026-12-24
last_verified: 2026-12-08
---

**Difficulty removed:** burning multiple spawn/Write attempts to mechanically bind a published-text-writer-gate witness to a body whose NBSPs no model emission can carry (YIML-3883 reply, 2026-12-08).

**Facts (proven, not assumed):**

- Model **emission** loses specific NBSPs: glm-5.3 Write attempts 3/3 dropped the second NBSP of «и\xa0в\xa0первом» (identical sha across attempts — deterministic); a spawned **sonnet** tech-writer returned the body missing that same NBSP plus «в\xa017:54» — despite an explicit warning about the exact spot. Digit-group NBSPs («276\xa0087») and most single-letter-word NBSPs survive.
- **Storage is faithful:** transcript tool_results (Read of the body file) hold all 26 NBSPs; python-made files hold them. The loss happens at text generation, not at recording.
- Therefore both published-text-gate witness shapes fail for NBSP-bearing bytes: POST_WITNESS needs Write == body (emission loses NBSPs → never equals), WRITER_OUTPUT needs the writer's returned text to contain the body (spawned writer's emission loses NBSPs → containment fails).

**Standing rule (user decision 2026-12-08):** emission-bound published text — ticket/PR comments, anything composed by the model for immediate posting — is written with **plain spaces from the start**, no per-post NBSP→space approval ask. NBSP (ru-text typography) remains only in **deterministically-composed static artifacts** (wiki pages, files, attachments) built via python, where no model emission carries the bytes. The delivery channel, not the language, decides: bytes that must ride model emission carry no NBSPs.

**Escapes still valid when an NBSP body must ship regardless:**

1. **Human-hand publish** (the gate is not engaged on a user-run shell): hand the user a one-liner — `! <cli> comment <KEY> --text @<python-made body file>` — bytes from disk, no emission involved.
2. **NBSP→space transform with explicit user byte-approval** (the ask names exactly what changes: N NBSPs → plain spaces, rest byte-identical); verified end-to-end on YIML-3883 (2026-12-08): the agent's own Write reproduces the body and POST_WITNESS binds without any escape.

**Rule of thumb:** decide the route from the artifact type before composing — static artifact → python with full NBSP typography; emission-bound post → plain spaces, no ask. Do not spend spawns trying to make an NBSP body ride model emission.
