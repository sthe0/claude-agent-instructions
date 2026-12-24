---
name: instruction-dev-queues
guidance: "Separate internal backlog items from incoming reports. Check who may file and act on each item before choosing a shared or separate queue."
description: "The 3-tier instruction-development tracking model (Core / Org / Project): each tier has a proactive internal backlog + a reactive report inbox, with a collapse rule when filers==editors and a stream-separation axis (separate queue vs separate label); Core venue is PUBLIC — split mixed items by tier at filing time, pre-publish check via check-org-neutral.py."
type: reference
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-value-emitted-to-an-external-channel-persists-beyond-recall, regularity:a-single-tracker-holding-both-backlog-and-reports-keeps-them-apart-only-by-a-label-the-digest-filters-on]
grounding_judged: 1090826efca3c3b7717160114cfd56cc4a3bf6bbeae4a74e3f9c58e6427244b4
created: 2026-06-30
last_modified: 2026-12-24
last_verified: 2026-07-04
---

# Instruction-development tracking — backlog + report inbox per tier

## Difficulty

To achieve **a planned destination for every instruction-development idea** — both the refinements *we* decide to make and the difficulties *users* report — instead of letting them accumulate ad-hoc on someone's local notes where they are lost between sessions, each instruction tier needs an explicit, durable place to track that work. Two distinct flows are easy to conflate: a **proactive internal backlog** (things the tier's *editors* plan to build) and a **reactive report inbox** (difficulties filed by people *without* edit authority, via self-improvement / the difficulty-channel). Without naming both and saying where each lands per tier, reports get planned-over and backlog ideas get filed as if they were external difficulties — and the digest that clusters difficulties (`core-difficulty-digest.py`, which pulls `labels=difficulty`) silently swallows planning items.

## Principle

To keep org-internal content off the public Core venue and planning items out of the difficulty digest, split an item that spans Core and Org content by tier at filing time, file the org-neutral half to the Core queue and the org-specific half to the org backlog cross-linked one-way from internal to public, run every body destined for a Core issue, PR or commit through scripts/check-org-neutral.py before posting, and give backlog items the backlog label and reports the difficulty label.

## Goal class

separating instruction-development streams and tiers at filing

## Grounded in

- [[a-value-emitted-to-an-external-channel-persists-beyond-recall]]
- [[a-single-tracker-holding-both-backlog-and-reports-keeps-them-apart-only-by-a-label-the-digest-filters-on]]

## Guidance

**Working the queues:** before planning any queued item, verify it is still actual against the current artifact; on an author machine, fix-first — the backlog is the explicit second choice, never the silent default. Both rules (with their difficulties): `skills/self-improvement/policy.md` § Working a queued difficulty / § Author machine: fix-first, backlog-second.

The instruction system has three editable tiers (the `Core < Team < Personal` substrate of ADR-0001; "Org" and "Project" are org-specific instances of the editable middle/leaf — e.g. a company-wide tier and a single deployed project). **Each tier has two tracking flows:**

- **Internal backlog** — what the tier's *editors* (those with edit authority over that tier's instructions) proactively plan to build. Author-created planning items.
- **Report inbox** — difficulties filed by people *without* edit authority over that tier, surfaced during self-improvement and routed via the difficulty-channel (`file-difficulty.py`, which checks open records before filing: a judged match gets the evidence as a comment, or exit 3 under `--no-comment-on-match`; `record-experience.py new` asks a judge before creating a leaf). Reactive.

**Collapse rule.** When the set of *filers* equals the set of *editors* for a tier, the two flows have the same population and merge into **one queue** — there is no "external report" because everyone who reports can also plan. This is why the Project tier uses a single queue: project participants edit project instructions directly.

### The three tiers

| Tier | Backlog | Report inbox | Same-tracker? |
|---|---|---|---|
| **Core** (org-neutral) | GitHub Issues | GitHub Issues | yes |
| **Org** (org-wide) | **ORG-BACKLOG** | **ORG-REPORT** | no — two queues |
| **Project** (a single deployed project) | **PROJECT-QUEUE** | PROJECT-QUEUE | collapsed — one queue |

- **Core** — org-neutral instructions in `claude-agent-instructions`. Non-author machines file reports via the `github` difficulty-channel adapter (GitHub Issues, repo `sthe0/claude-agent-instructions`); authors also plan there.
- **Org** — org-specific-but-cross-project refinements. Split into two queues because the populations differ: internal org *users* file **ORG-REPORT** reports (they hit difficulties but don't own org instructions), org *authors* plan in **ORG-BACKLOG**. An internal-tracker difficulty-channel adapter targets the report queue.
- **Project** — project-specific refinements (e.g. a single deployed project). A project participant **designates one queue** via a machine-readable field (`agent-project.json` → `{"instruction_queue":"PROJECT-QUEUE"}`, discoverable from project cwd); because participants have edit rights, backlog and reports collapse onto it. The queue is structural config, not prose — `file-difficulty.py` resolves it from the field; classifying *which tier a target belongs to* is the model's cognition, the queue *lookup* is the structure.

### Stream-separation axis (keeping the two flows formally distinct)

How reports stay distinguishable from backlog depends on whether the tier has one tracker or two:

- **Two trackers** (Org) — the **queues themselves** separate the flows: ORG-BACKLOG = backlog, ORG-REPORT = reports. Nothing more needed.
- **One tracker** (Core = GitHub Issues) — separate by **label**. Reports carry `difficulty` (the github adapter's `DIFFICULTY_LABEL`, set on every filed report; `core-difficulty-digest.py` pulls **only** `?labels=difficulty&state=open`, so it sees reports and never backlog). Backlog items carry a distinct label (`backlog`, the adapter's `BACKLOG_LABEL`) and are therefore excluded from the difficulty digest by construction.
- **Collapsed** (Project) — one queue, one population; sub-distinguish by label/component within PROJECT-QUEUE only if a project later wants the split.

The symmetry: "a separate destination for each flow" is realized as a **separate queue** where the tier has a tracker per flow, and as a **separate label** where one tracker holds both.

### Split by tier at filing time — the Core venue is PUBLIC

The Core repo `sthe0/claude-agent-instructions` **including its GitHub Issues is public**: filing there is publication to the open internet, and GitHub e-mails the full body to repo watchers at creation time (irrecoverable by any later edit or deletion; a PATCHed issue also keeps its old body publicly visible in edit history — full remediation is delete + recreate).

Therefore an item that spans Core + Org content is **split by tier at filing time**, never filed as one entry: the org-neutral half goes to the Core queue, the org-specific half (internal system codenames, org tool/product names, internal repo layout, queue keys) to the org backlog (ORG-BACKLOG), cross-linked **one-way, internal → public** — the public side carries no queue key and no internal identifier. Mechanical enforcement: run every body destined for a Core issue/PR/commit through `scripts/check-org-neutral.py` **before** posting (exit 1 = org-internal markers found); checking after posting re-creates the exposure the rule exists to prevent. Incident that grounded this: a parked-program backlog entry (2026-07-04) published donor codenames on the public tracker and was remediated by checked replacement + `deleteIssue`.

## See also

- `~/.claude-agent/config.md` § `difficulty-channel` — the per-machine channel (`github`/an internal tracker) and its ORG-REPORT/GitHub-Issues targets.
- `~/claude-agent-instructions/docs/adr/0001-consensus-architecture.md` § Difficulty-accumulation — how a flagged report cluster graduates into a backlog item.
- `~/claude-agent-instructions/skills/self-improvement/` — where a report is filed (non-author machines) and where tier→queue routing is applied.
- [[handling-escalations]], [[spawning-specialists]] — the coordination surfaces that surface difficulties in the first place.
