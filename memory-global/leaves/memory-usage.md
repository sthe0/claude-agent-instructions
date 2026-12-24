---
name: memory-usage
description: "Check mutable claims against their source. Before saving, confirm the scope, audience and actual destination. Keep secrets out of memory."
review_sources: [CLAUDE.md, scripts/setup-project-memory.sh, scripts/hook-memory-retrieval.py, scripts/lib/memory_query.py, scripts/memory-retrieval-calibrate.py]
type: reference
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-memory-leaf-describing-mutable-state-ages-while-its-live-source-moves, regularity:a-recorded-remedy-is-absent-at-the-act-it-governs, regularity:a-memory-that-records-every-task-charges-later-tasks-for-entries-they-never-use]
grounding_judged: 71f98b6d0fb360347df03b49cf4762a80c3241037a4464a79ff17b4d2418d1f4
grounding_override: The leaf bundles several clauses resting on different regularities; across two judge rounds the judge alternately names a missing ground and then an irrelevant one among the added grounds, so no single grounded_in satisfies both; the repair is a per-clause split of the leaf, a content change outside this in-place conversion.
created: 2026-06-25
last_modified: 2026-12-24
last_verified: 2026-12-24
---

## Difficulty

The three memory scopes (personal / global / project) say *where* a fact goes but not *when* to read it, *when* to trust it, or *what* must never be persisted. Without these rules memory drifts: stale mutable state gets presented as current, ephemeral task state bloats the index, and behavioral rules land in leaves where the always-loaded surface never sees them.

## Principle

To keep memory trustworthy and findable, read the relevant scope index when a task touches a known domain, reconcile any mutable-state leaf against its live source before presenting it as current, cite a source line for OS-, binary- and version-dependent claims, write only durable non-obvious facts, and never persist ephemeral task state, one-session plan drafts, secrets or behavioral rules in memory.

## Goal class

memory that stays accurate, lean and retrievable

## Grounded in

- [[a-memory-leaf-describing-mutable-state-ages-while-its-live-source-moves]]
- [[a-recorded-remedy-is-absent-at-the-act-it-governs]]
- [[a-memory-that-records-every-task-charges-later-tasks-for-entries-they-never-use]]

## Guidance

- **Read** the relevant scope index when the task touches a domain it knows, when the user references prior-conversation work, or before assuming repo/infra conventions.
- **Verify** specific paths / function names / flags from memory before recommending them — code moves. A leaf describing **mutable state** (PR/ticket status, working-tree contents, "pending"/"in progress" work, a session checkpoint) must be reconciled against the live source (VCS status / VCS log, PR API) **before** you present it as current; a checkpoint's own "next session" checklist counts only if you actually run it.
- **Write** durable, non-obvious facts only within the requested scope. Resolve the destination and actual readers. Native and project paths may alias. Separate the current action from the original case. A request to review or report only excludes writes. Keep private facts out of shared trees.
- **Cite the source for OS / binary / version-dependent claims** — add a `> verified by: …` line (manpage, log line, command output, doc URL). Without it, future you treats a stale claim as ground truth and wastes diagnosis time.
- **Do not** write: ephemeral task state (use the task list), one-session plan drafts (use a plan file), secrets, content already covered by `CLAUDE.md`.
- **Behavioral rules** ("always X", "never Y") belong in `CLAUDE.md` or a skill / agent prompt — not in memory.

## Retrieval channel

*Difficulty removed: a recorded norm sits in a leaf nobody opens because the index line that points at it never matched the moment it was needed.*

- **Candidates.** Where enabled, `scripts/hook-memory-retrieval.py` searches global and project leaves, excluding indexes. The hook ranks the name, incident description and body prefix with BM25F. It shows up to three pointers per prompt. A pointer displays `guidance` when available, followed by the path. Previously shown paths are suppressed for that session.
- **Query text.** Only the ranking query drops the generated specialist header. Russian word hints can add search terms. Neither operation changes the original prompt, constraints or grants.
- **Limits.** The model still checks relevance. Short prompts, a partial read within the time budget, deduplication or a score below the cutoff can all produce silence. Open a known relevant leaf directly when needed.
- **Calibration.** After substantial corpus changes run `python3 scripts/memory-retrieval-calibrate.py --no-write`. Exit 3 reports stale hook constants without writing a result. Check the proposed values on short tasks and separate project samples. Update the constants if justified and rerun without `--no-write` to write [aggregate results](../../docs/operations/memory-retrieval-calibration.json). The sample uses held-out incident blocks and synthetic English and Russian queries. It cannot predict quota savings.

## Curating grown leaves

A size finding is a signal to review navigation and shared causes. Preserve the evidence, references and current guidance. Separate distinct difficulties when a split is justified. Use the [curator procedure](../../skills/specializations/curator/SKILL.md) for an authorized split in a worktree. A report-only request stops at recommendations.

## See also

- [memory-hierarchy.md](memory-hierarchy.md) — when to spin off `<subdir>/MEMORY.md` sub-indexes.
- [leaf-schema.md](leaf-schema.md) — the retired `leaf/v1` section shape ordinary leaves once opted into.
