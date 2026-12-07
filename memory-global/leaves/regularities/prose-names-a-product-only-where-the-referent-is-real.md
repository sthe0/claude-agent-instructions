---
name: prose-names-a-product-only-where-the-referent-is-real
description: Instruction prose that names a host product where a generic term carries the same meaning adds brand specificity with no functional gain; the generic term (root-manager process, separate process, the harness, the agent) replaces it without loss of meaning.
type: reference
schema: regularity/v1
generality: 1
induced_from: []
order_derived: si-debrand-claude-mentions
introduced_by: si-debrand-claude-mentions
created: 2026-12-07
last_verified: 2026-12-07
---
# Prose names a product only where the referent is real

## Regularity

Instruction prose has two kinds of product mentions. A mention whose referent is the product itself — a real path, an env-var contract, the literal file the harness loads, an actual command or launcher, a host identity, a version floor, a historical record — is load-bearing: removing it removes information. A mention in the other kind — persona lines ("a Claude Code root"), spawn parentheticals ("a separate `claude -p` process"), narrative agent-doers ("Claude fetches this README") — names the product where a generic term carries the same meaning, and the generic term (root-manager process, separate process, the harness, the agent) replaces it with no loss. The second kind accumulates: each occurrence suggests the mechanism is product-specific when it is not, and a reader cannot tell the load-bearing mentions from the balast without checking each one.

## Generality

Level 1 — ranges over instruction and documentation prose that describes the agent system's own mechanics. It is not claimed for mentions of the product as the product (install instructions, host comparison, version requirements), where the brand name IS the information.

Generalized from an order on 2026-12-07.

## Derived from order

<!-- Language exception: the user's order of 2026-12-07 (two messages) and the challenge that fixed the class boundary, quoted verbatim in Russian; an English rendering follows. -->

«Давай отдельной правкой после текущей уберем из инструкций ссылки на claude, claude code там, где можно без них обойтись. А там, где обойтись нельзя – назовим мне причину, почему нельзя.»

«Причем не только из инструкций разработчика/рецензента»

«А зачем нам явно говорить в инструкциях об устройстве spawn-specialist.py? Зачем нам реальные пути? Зачем нам трейлер атрибуции?»

English rendering: Let's make a separate edit that removes from the instructions the references to claude / claude code wherever we can do without them; and where we cannot do without them, name me the reason why we cannot. — And not only from the developer/reviewer instructions. — Why do we need to say explicitly in the instructions what spawn-specialist.py is made of? Why do we need real paths? Why do we need the attribution trailer?

## Induced from

No leaf: this regularity is generalized from the order quoted in "Derived from order" above, not from recorded experience or a rule leaf.

## Refutation

A replacement of the second kind observed to lose load-bearing information — a spawned specialist can no longer tell what process it runs in, or a doc reader can no longer tell which host a sentence is about — would show the "same meaning" premise false for that class of occurrence.