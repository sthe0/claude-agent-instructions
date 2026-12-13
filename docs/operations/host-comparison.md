# Comparing coordination hosts

Difficulty removed: tasks run on different hosts (Claude Code, OpenCode, Cursor) land in the same ledgers, so one host's convergence, quality, cost and active time could not be set against another's. `agent-report.py host-comparison` groups tasks by the host that worked on them. The hosts themselves are described in [opencode-host.md](opencode-host.md); the decision is [ADR-0015](../adr/0015-opencode-host.md).

## Command

```
python3 scripts/agent-report.py host-comparison
```

It reads the existing ledgers and engine state files and prints the task figures per host and per task weight.

## How a task gets its group

A task is a pair (engine session, task id). One session can hold several tasks over time, and a reopened task is still one task. The group comes from the root sessions that worked on the task, never from its spawned specialists and never from the host that finished it:

1. **unknown** — any root session of the task has no recorded host, or any row or spawn of it carries none. Rows written before the host stamps existed are never back-filled; they read as unknown.
2. Otherwise the hosts are collected from the engine state's host bindings and from the quality rows of the task.
3. One host gives that host's group. Claude Code plus OpenCode gives **mixed**, counted for neither host. Any Cursor session puts the task in the separate `cursor` group.

A spawn follows its task's group. A spawn that cannot be tied to a counted task goes under `no task`.

## Cost and cycles

A reopened task's rows are cycles: counts and active time are summed over them, and the rating is the last row's. A cost that is not wholly recorded in any cycle stays out of every sum and mean; it is never counted as zero. An OpenCode root's cost is its own session plus its child sessions; a Claude task is compared on its spawns only, so a root's part is added only for the host that records it. If any part is unknown, the whole task's cost is unknown.

## What the report does not settle

Difficulty removed: the rating column was read as a measure of output quality, and two hosts were compared on what each said about itself.

The report counts convergence, cost and active time. Its `self-rating` column is the rating the agent proposed for its own task; in a run with no human at the closing question the same agent also confirms it. It says nothing about which host produced the better result.

To compare the quality of two runs of one order, anchor both to the historical solution of that order and judge two axes:

1. **Understanding of the order.** How well and how adequately the solver understood what was asked, and the path by which it got there: what it asked, what it looked up, what it assumed without checking.
2. **The solution and its result.** What the solver built, set against the historical solution: what matches, what is missing, what is extra, what is wrong.

Neither axis takes the solver's own rating as evidence. Where no historical solution exists, say so and name what the comparison rests on instead.

## What a reader may assume about old rows

A spawn row without a task id is attributed to the only task its spawner session is known to have run. A quality row of a reopened task written before the engine counted only a cycle's own spawns carries a cumulative cost, so the summed cost of such a task may be overstated; only rows written after that change are exact.
