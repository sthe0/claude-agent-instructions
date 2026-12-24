---
name: delegatable-work-patterns
description: "Decide whether to delegate exploration or monitoring. Check permission, context cost, search scope and evidence for negative findings."
review_sources: [CLAUDE.md, config.md, scripts/spawn-specialist.py]
type: feedback
created: 2026-06-17
last_modified: 2026-12-24
last_verified: 2026-09-27
---

# When delegation helps

## Current guidance

Check user and client constraints on delegation first. If delegation is unavailable or out of scope, use focused local commands and the permitted review path. For a managed specialist step, follow [[spawning-specialists]] so the engine can apply the relevant scope, budget and evidence checks.

- **Waiting for a result.** Use the launcher's waiter or completion mechanism in [[long-job-monitoring]]. Reading the same log repeatedly consumes context. Reassess when the status changes or a delay warrants investigation.
- **Exploring a large tree.** First scope a local search to the actual checkout. When a separate read-only investigation is authorized and saves context, specify the root, exclusions, question, evidence and return size. A search starting at the home directory can cross unrelated network mounts. See [[home-dir-arc-fuse-mounts]].
- **Choosing a model.** Verify how the active launcher resolves the model and which limits apply. Weigh the cost of preparing another context and reading its answer against local work. Check [[token-economy-plan]] for dated measurements.

## Root responsiveness

Keep the parent able to accept corrections and the user informed while work continues. Follow the active client's wait and update rules. For the Claude coordinator, check `root-bash-call-max-min` and `root-silent-max-min` in [config.md](../../config.md). Keep long output at a known absolute path. Verify the working directory before interpreting a background job's result.

## Negative findings

**A delegated NEGATIVE finding carries its probe list, or it is `UNKNOWN`.** Delegation's whole point
is that the tool volume stays in the sub-agent and only the conclusion returns — which means a return
of the form *"there is no X"* arrives with the one thing needed to weigh it already discarded: what
the sub-agent actually looked at. A positive finding survives this (an observation is an observation);
a negative does not, because its strength is exactly the coverage of the probes behind it, and the
parent cannot see them. So:

- **When the brief asks a sub-agent to establish an absence** ("is X still used?", "does Y exist
  anywhere?", "is there any caller of Z?"), require the return to state **what was probed** — the
  concrete commands / paths / tables, not a summary — and to mark any probe it could not run, and why
  (missing permission, unreadable file, tool absent).
- **A negative arriving without that list is `UNKNOWN`, not `ABSENT`.** Do not amplify it into a
  conclusion, and never into an irreversible recommendation (shut it down, delete it, it's dead). Ask
  the sub-agent for the list, or run the decisive probe yourself.
- **Before accepting any absence, name the mechanism that would explain the observed behaviour and
  check *that*.** A name-filtered process grep cannot find a kernel NAT rule; enumerate the candidate
  mechanisms first, then confirm the probes cover them.
- **A positive counter-signal outranks a bounded negative** — always. Byte counters, timestamps, live
  traffic, a user saying "I use this daily" are observations; a probe that did not find something is a
  statement about the probe. If they conflict, the negative is wrong until its coverage is shown.

*Difficulty removed:* delegation structurally destroys the parent's ability to audit a negative
finding's coverage, so a bounded sub-agent negative gets amplified into a confident parent conclusion
with nothing in between — see [[2026-09-27-negative-finding-amplified-from-bounded-probe]] (a fork's
"no proxy process on that VM" became "forgotten rudiment, can be shut down"; the VM was carrying the
user's daily VPN traffic through a NAT table neither of us had read). The principle:
[[verdict-covers-the-evidence-domain-it-claims]]; the mechanized template for a three-valued answer:
`scripts/lib/hook_wiring.py`.

## Historical incidents
- 2026-06-17 self-improvement audit (this leaf's origin) — user asked "how often were sonnet/haiku used for subtasks, how often *could* they have been, where should a sub-agent have replaced inline work". Answer above. Fix: CLAUDE.md § Cost discipline + § Recognizing when to delegate updated to mandate explicit model tier and to list patterns A/B as delegate-always.
- 2026-06-23 — a Pattern-B `Explore` spawn for roadmap grounding was launched with the target files named but the search root left unpinned; with cwd under a VCS FUSE mount it began a broad search across `/home/the0` (5 such mounts). User caught it. Fix: the "pin the search root" rule above + the `hook-multi-mount-search-guard.py` guard + [[home-dir-arc-fuse-mounts]].
- 2026-09-27 — a reconnaissance fork returned a bare negative ("no proxy process on the peer VM, no policy routing") with no probe list, plus a second wrong negative ("no sudo there" — passwordless sudo was available). The parent amplified it into "forgotten rudiment, can be shut down" about a host carrying the user's daily VPN traffic. User caught it. Fix: the § Negative findings return-contract rule above + [[2026-09-27-negative-finding-amplified-from-bounded-probe]].
