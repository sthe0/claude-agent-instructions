# ADR-0015: Order and method are separate — the user agrees their own side, the executor owns the how

- Status: Proposed 2026-12-08
- Amends: [ADR-0014](0014-order-agreement.md) (amended in place; it stays Proposed)
- Statement in the instructions: [order-and-method.md](../../memory-global/leaves/order-and-method.md); mechanisms: [scripts/agentctl/README.md](../../scripts/agentctl/README.md)

## Context

[ADR-0014](0014-order-agreement.md) made the user agree the agent's understanding of the order before any stage is written. In practice the text the user agreed mixed two things: what the user wants, and how the agent meant to do it. Two failures followed.

- The user was asked to judge engineering choices they had not asked to judge, or they approved a method and never saw the result they would get. A question that offered two mechanisms and asked which to take was the same defect in question form.
- The same mix repeated one level down. A parent wrote how the product is built into a child's brief or a stage description, so the child could not tell what was wanted from what was only suggested, and a better way of working could not be taken without asking the parent again.

Both come from one missing distinction: what belongs to the one who orders, and what belongs to the one who executes.

## Decision

1. **An order has two sides.** The customer's side (the place, what is missing, the product in the user's terms, the acceptance checks, the binding conditions) is what the user agrees, through `order-agree` on their marked answer. The executor's side is the agent's understanding of the same order; it is shown beside the first and is not agreed.
2. **Three kinds of statement are told apart:** method, how the product is built, and the result in the terms of the user's activity with its acceptance checks. Only the third belongs on the customer's side or in a question to the user. A condition is sorted by the terms it is stated in, and a label ("binding condition", "method") does not change what a statement is.
3. **A deliberately set requirement on the how is a binding condition**, recorded under its own label with its own identifier and carried below at its current text. The user is asked whether they have any, never which mechanism to take. An executor's objection to a condition goes back to the user (`replan --breaks-condition`, `condition-decide`).
4. **The plan follows the agreed order.** A change of method or of how the product is built that keeps the result and the acceptance checks is the executor's and is self-approved. A doubt about the product or a check goes back to the agreement (`order-executor-revise` revises the executor's side). Noticing the doubt stays the agent's judgment.
5. **The relation repeats at each level of delegation.** A parent's statement of how the product is built in a brief or a stage description is a defect; what it needs of the how stands as a binding condition. Work above the size line is an order and carries five headed parts in its brief; below it, an instruction. A parent agrees with a child resources, permissions and binding conditions only. A child above the line first writes its understanding of the stage's order, and the ordering session confirms the text it read before the child's plan or a replan can proceed.
6. **Understanding and planning are work of the same kind as a stage:** each has an estimate, an actual and recorded experience. The understanding estimate is shown beside the order with the planning budget and is not agreed apart. Experience leaves record the phase a difficulty was met in (`met_in`) and, per order type, the understanding estimate and actuals (`understanding_effort`).
7. **Every overrun of unfinished work opens a difficulty,** on every scale and on a single stage. Two lines measure it: the user line (against the estimate the user approved) belongs to the user; the difficulty line (against the last agreed estimate) and the replans scale belong to the agent, which acknowledges them after a recorded difficulty. Settled work leaves a calibration record, not a difficulty.
8. **A frame used as a detour that supplies an element the plan lacks is a service plan; "sub-plan" means only the plan by which a stage's executor makes the stage's product.** The verbs `push-subplan` and `pop-subplan` keep their names.

The instructions state the distinctions and point to the engine; they do not lay out the engine's mechanisms line by line, and a mechanism that only serves one distinction needs no rule of its own there.

## Consequences

- The user sees and judges only their own side; a plan or a method no longer asks for their approval.
- A parent cannot pass its method to a child as if it were a requirement; the engine's brief site refuses a brief whose order part states how the product is built.
- A requirement on the how is not lost: it survives as a binding condition and is decided by the user when the executor objects.
- Where the engine has a mechanism with no counterpart rule in the instructions, that is intended. The correspondence is not line by line.
- Disagreements between this text and the code found while writing it: "every overrun opens a difficulty" holds for unfinished work only; the engine has no dedicated return marker for the reconstruction hand-back, which uses the ordinary `INCOMPLETE:` marker; a difficulty-line fire outside understanding is the user's while the session has no user-approved order.
- Assumption: the instructions' wording of the distinctions is read by the model; no gate checks the sorting of a statement into the three kinds beyond the brief-site judge.
