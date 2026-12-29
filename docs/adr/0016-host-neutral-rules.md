# ADR-0016: Host-neutral rules — a hook translates its program's event, the rule judges a neutral one

- Status: Accepted 2026-12-28
- Operations page: [hook-rule-placement.md](../operations/hook-rule-placement.md)

## Context

The difficulty: Core's rules were written inside hooks, and a hook is written against the events of one agent program, Claude Code. The program that runs the agent is called the host below. [ADR-0015](0015-opencode-host.md) brought in a second host, OpenCode, by imitating Claude Code's events, so the rules stayed tied to the form of those events. Each further host would need another imitation of a program it does not resemble. Worse, a rule could not tell "this did not happen" from "this host did not say": a missing field read as an empty one, and a rule that lacked what it needed could stay silent without anyone noticing.

Three rules served as the trial: the production-edit gate (`hook-state-gate.py`), the canonical-checkout guard (`hook-guard-canon-readonly.py`) and the turn-end gate (`hook-turn-end-gate.py`).

## Decision

1. **A rule lives in `scripts/lib/rules/` and knows no host.** It is entered through `decide(event, host)`; a rule that ignores the host still takes it, so that every rule is called the same way. The turn-end rule also takes what a host or a test may replace: the model its judges ask, the judge of a yes-or-no question, the loader of the engine's state, the time limits and, optionally, the checks themselves. A rule reads no standard input and names no payload field, log entry or tool of any host. `scripts/verify-host-neutral-rules.py` checks this for the rules and for every repository module they import. It looks for the names of Claude Code, the host the rules came from; names of other hosts are left to the reviewer.
2. **The event says what happened, not how a host reported it.** `scripts/lib/rules/event.py` defines three: a command about to run, files about to be changed, and a turn that has ended. One event names several files because one Codex patch can change several; the strictest answer for any of them is the answer for the event.
3. **Each host has its own translator: the hook file on Claude Code, the bridge on OpenCode.** It turns its host's event into a neutral one and the decision into the answer its host understands. It also owns what exists only on that host, such as the reader of Claude Code's session log. Names a person must recognise in a refusal, such as the tool that asks the user, are passed to the rule by the translator.
4. **What a host did not say is `None`, and a rule that needs it answers "cannot be judged".** The answer names the missing facts. One exception is kept from the old behaviour: without a session id the turn-end rule takes an unexplained failure as one with no diagnosis on record, and refuses. What to do next is the translator's choice, because hosts differ in what they can safely do; the three Claude Code hooks keep the behaviour they had.
5. **Rules move one at a time, when a host needs them.** The operations page says for each hook whether a move is possible and what stands in its way. A move does not make a host supply a fact it lacks.
6. **OpenCode asks the three rules directly.** The bridge describes OpenCode's own event in the rule's terms (`scripts/lib/opencode_rules.py`) and asks the rule through `scripts/opencode-rule.py`. The turn-end rule learns what the turn held from a record the bridge keeps as the turn goes on (`scripts/lib/opencode_turn.py`), not from the imitated session log. The other hooks stay behind the bridge, which builds events in Claude Code's form for them. On OpenCode the way through the three hook files remains only so that `scripts/opencode-rule-compare.py run` can put the same events to both ways and report every difference.

## Rejected alternatives

- **Rewriting the rules for each host.** Rejected: the copies drift apart. ADR-0015 rejected native OpenCode plugins for the same reason.
- **Designing the complete event model for all 39 hooks first.** Rejected: fields that no rule reads would be guesses about hosts nobody has tried. The check reports a field that no rule reads.
- **Taking every hook off the bridge in one step.** Rejected: the bridge is the live path, and a change of all hooks at once could not be compared with the old behaviour rule by rule.

## Consequences

- A rule can be tested with a plain event, without a host's payload or session log.
- `scripts/tests/test_rules_other_hosts.py` translates OpenCode events and Codex's documented events into neutral ones. All three rules reach both of their outcomes on OpenCode. On Codex the first two do; the turn-end rule does not, because the documented `Stop` event does not carry what happened in the turn.
- The imitation did not shrink when OpenCode began to ask the three rules directly: the other hooks still read it. A part of it can be removed only when the last hook that reads that part has moved.
- No Codex session was run. The Codex result rests on its public documentation, and support for Codex is not installed.
- A new hook that judges an action or a turn should keep its rule in `scripts/lib/rules/` from the start.
- `plan_turn.py` and `task_reminders.py` in the same directory hold conditions and texts that the engine and a hook share. They depend on the engine's state and recorded times, not on a host's event, so they are called directly and have no `decide`.
- Assumption: the neutral events fit a third host because Codex's documented events could be translated into them. Running a real third host is what would refute it.
