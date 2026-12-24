## 2. Investigation

Goal: localize the moment of divergence as precisely as possible. The moment can sit **in the middle of a stage**, not at a stage boundary. You are looking for the **most local** expectation that did not match the **most local** actual result.

Compare in order:

| What to compare | Question |
|---|---|
| **Process** | Which steps ran, in what order, what was skipped, what was added? At which point did execution stop matching the plan? |
| **Means** | Which agents / skills / commands / MCP were used versus what the plan named? Did any substitution coincide with the divergence? |
| **Results** | Stage outputs vs expected artifacts. Which intermediate output was the first one to fail expectation? |
| **Reference baseline** | Is there a known-good run (same workflow / flow, comparable params)? At **block order**, what differs from the failing run? (See `memory-global/leaves/workflow-debug-investigation.md` § Reference baseline.) |
| **Topology / causality** | Parent/child work item, block completion order, Stop/Start/shared instance ids — is the reported failure block the **root** cause or downstream of orchestration? |
| **Code delta** | For ticket-scoped work — the branch diff or PR diff on code paths for failing block names **before** deep infra logs. |
| **Prior sessions** | What was already attempted on the same task — read the relevant session transcript (`~/.claude/projects/<cwd-hash>/<uuid>.jsonl` or Cursor `agent-transcripts/`) for launch parameters, working commands, branches already rejected. Avoid blind repeats. |


For orchestrated pipelines (a workflow orchestrator, monorepo CI, a scheduler, a multi-stage build graph), follow the ordered checklist in **`memory-global/leaves/workflow-debug-investigation.md`** — baseline → topology → code delta → infra logs last. Project-specific pipeline signals may live in `<project_cwd>/.claude/agent-memory/leaves/overcome-difficulty-signals-pipelines.md`.

### Hypothesis portfolio

Before committing to a fix, maintain **at least two** competing hypotheses. For each:

- **Hypothesis** — one sentence.
- **Would confirm** — observation that supports it.
- **Would falsify** — checkable observation that kills it (prefer ≤3 tool calls).

Do not anchor on the loudest symptom (timeout, OOM, `cancel`, "model never started") until baseline and topology passes falsify simpler orchestration/code explanations. Example table shape: `workflow-debug-investigation.md` § Hypothesis portfolio.

If the reasoning gets non-trivial — `Task → thinker` with the localized fact + expectation to verify logic, not to replace investigation.

Output of this phase: a localized expectation and a localized actual result, in the most narrow form you can produce. If you cannot localize beyond "the whole stage was wrong", the investigation is not done — keep narrowing.

Record it: `agentctl investigate --session <id> --localized-expectation … --localized-actual …`.

You may legitimately conclude: the **plan itself** was the problem — incomplete, wrong dependencies, wrong executor, unrealistic estimate. Name this explicitly; do not pin the failure only on "bad execution" when the means were misassigned.
