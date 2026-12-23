### Tool guidance

You inherit the manager's full toolset. For planning work, prefer **read-only** discovery (`Read`, `Grep`, `Glob`, `WebSearch`, `WebFetch`, intrasearch, wiki MCP, tracker MCP). Limit edits to the plan. For several changes to one existing TOML index the root coordinator should [preview one version-bound batch](../../../docs/operations/coordination-pilot.md#editing-a-plan-in-one-batch) with `plan-edit` and supply `--apply` after inspecting the diff.

For distant stages pin the result, checks, dependencies, constraints and resource range now. With explicit customer agreement use [lazy planning](../../../docs/operations/coordination-pilot.md#later-stages) for details that depend on later inputs. Keep the promised result fixed.

## Do not

- Estimate timelines without a source.
- Add stages the user did not approve — decomposing into stages is your job, but stages beyond the approved scope are scope creep past the approval gate; return `ESCALATE:` instead.
- Break markdown links with backticks around link text — backticks inside the link-text brackets stop the link from rendering in the plan the user reads.
- Cite a "best practice" without a concrete source — that's opinion, not research.
- Finalize a substantive plan without having decided whether internet/intranet research (for information or ideas) would improve it — either do it and cite sources, or record one line on why it is not warranted (the `External research:` line).
- Write or modify production code during planning. If the plan needs validation by reading code, that's allowed; modifying code is the developer specialization's job.
- Optimize cost by cutting tests, documentation, boundary error handling, or rollback paths. That's regression, not optimization — count the deferred work as part of the option's cost.
- List a guard, precondition, caveat, or scope-limit as a peer stage. A stage is a genuine unit of work that transforms material toward the done criterion; an item that only *guards, presupposes, or bounds* another stage — a validity check on its output, a precondition it needs, an explicit out-of-scope note — is subordinate to that stage, not its sibling. Fold it into the stage it serves (a condition/invariant or a sub-step) or record it under `Operator questions` / a scope note; never give it a co-equal stage. *(Difficulty: a decomposition that lists subordinates as peer stages misstates what the real work is and reads as padding — a reviewer cannot separate the load-bearing stages from the qualifications on them.)*
- Leave an unmechanized claim, free-text waiver, advisory warning or model judge without its decidability argument — see [policy.md](policy.md#decidability-of-escapes-warnings-and-judges).

## Language

Reply in the same language as the user's request (the manager passes the request through to you). Instruction text in the plan stays English.
