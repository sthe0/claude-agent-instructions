---
name: prose-names-a-product-only-where-the-referent-is-real
guidance: "Product names help when behavior depends on the client. Shared instructions can use a role or operation when the client makes no difference."
description: Instruction prose that names a host product where a generic term carries the same meaning adds brand specificity with no functional gain; the generic term (root-manager process, separate process, the harness, the agent) replaces it without loss of meaning.
type: reference
schema: regularity/v1
generality: 1
induced_from: []
rule_derived: "The debrand rule of si-debrand-claude-mentions: instruction prose names the product only where the referent is real; the order fixed the replaceable class, and the kept kinds carry their reasons in the task inventory."
introduced_by: si-debrand-claude-mentions
created: 2026-12-07
last_modified: 2026-12-24
last_verified: 2026-12-07
---
# Prose names a product only where the referent is real

## Regularity

Instruction prose has two kinds of product mentions. A mention whose referent is the product itself — a real path, an env-var contract, the literal file the harness loads, an actual command or launcher, a host identity, a version floor, a historical record — is load-bearing: removing it removes information. A mention in the other kind — persona lines ("a Claude Code root"), spawn parentheticals ("a separate `claude -p` process"), narrative agent-doers ("Claude fetches this README") — names the product where a generic term carries the same meaning, and the generic term (root-manager process, separate process, the harness, the agent) replaces it with no loss. The second kind accumulates: each occurrence suggests the mechanism is product-specific when it is not, and a reader cannot tell the load-bearing mentions from the balast without checking each one.

## Generality

Level 1 — ranges over instruction and documentation prose that describes the agent system's own mechanics. It is not claimed for mentions of the product as the product (install instructions, host comparison, version requirements), where the brand name IS the information.

Written from the debrand rule of 2026-12-07 (rule_derived); no experience source yet.

## Induced from

No leaf: this regularity is written from the debrand rule named in rule_derived, not from recorded experience; an experience source, when one appears, supersedes the rule mark.

## Refutation

A replacement of the second kind observed to lose load-bearing information — a spawned specialist can no longer tell what process it runs in, or a doc reader can no longer tell which host a sentence is about — would show the "same meaning" premise false for that class of occurrence.