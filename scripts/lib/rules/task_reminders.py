"""What a task still owes before it may close, and the words that say so.

The engine says it in its own answers on any host; a hook says it at a moment of its host. Both
take the conditions and the texts from here. `state` is the engine session as the mapping its
state file holds, so a hook needs no engine to read it.

The moments differ on purpose. The engine names an owed record once it can be made: the plan when
it is approved, the result, the status and the experience when the stages are settled. The prompt
hook runs at every message, and names what is owed from the start.

The time allowed to git differs too, and belongs to whoever asks. A hook gives each question its
own short limit and is silent about a failure, since its host shows the text as a hint. The engine
answers a command somebody waits for, so all its questions share one limit, and it says when git
gave no answer.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import NamedTuple, Protocol

from .event import Host

PUBLICATION_PHASES = ("plan", "result", "status")
MAX_NAMED_LEFTOVERS = 5

SHARED_BRANCH = re.compile(
    r"^(trunk|master|main|develop|release[-/]|releases[-/]|stable)",
    re.IGNORECASE,
)

NO_PLAN_YET_STEP = (
    "settle the order first (`agentctl order-list` shows what is open), then author the plan "
    "and `agentctl submit-plan`"
)
WAIVED_LANDING_REMINDER = (
    "[resolution-reminder] This plan has a landing waiver. Verify the agreed result "
    "with `agentctl verify-final` before the resolution ask."
)
DIRECT_PUSH_ADVICE = (
    "Core supports a direct landing without a separate human reviewer. "
    "Only for an authorized integration, use the direct route under the repository's "
    "confirmation rules. Push capability alone does not grant publication authority. "
    "See memory-global/leaves/landing-discipline.md."
)
MERGED_LEFTOVER_ADVICE = (
    "Local branch tips reachable from origin/{trunk}: {branches}. "
    "Check ownership, retained work and cleanup authorization. Preserve unrelated branches. "
    "See memory-global/leaves/landing-discipline.md."
)


def landable_text(host: Host) -> str:
    return (
        "A branch looks landable. Only for approved integration, preview with "
        "`python3 scripts/land-branch.py --check` and land before the resolution "
        f"{host.question_tool}. Confirm trunk authority and check ownership before cleanup. "
        "Respect local-only and PR-only tasks. See memory-global/leaves/landing-discipline.md."
    )


def unpushed_text(host: Host) -> str:
    return (
        "The working branch has unpushed commits. Honor a local-only order. "
        "For an approved remote delivery, push only to the agreed branch before the resolution "
        f"{host.question_tool}. Check integration authority separately. "
        "See memory-global/leaves/landing-discipline.md."
    )


def landing_reminder(host: Host, ask_marker: str) -> str:
    return (
        "[resolution-reminder] The stages are settled. Verify the agreed delivery target. "
        "For approved integration, land before `agentctl verify-final`. "
        "For a local-only or PR-only order respect that limit and check the applicable waiver. "
        f"Complete any authorized landing before the resolution {host.question_tool} with "
        f"{ask_marker} and the proposed 1-5 quality rating as its first option."
    )


def closing_reminder(host: Host, ask_marker: str) -> str:
    return (
        "[resolution-reminder] The agentctl session is parked at the "
        "resolution gate (node=RESOLUTION, not yet passed). Per CLAUDE.md "
        "§ On task resolution, do NOT close the task on this message "
        "regardless of its wording. Respect the approved destination. A hint "
        "does not authorize publication or cleanup. Verify delivery before the resolution "
        f"{host.question_tool}. Give a "
        "one-line recap (`Requested: X. Delivered: Y.`) and ask the user to "
        f"confirm explicitly via the resolution {host.question_tool} carrying the "
        f"literal marker {ask_marker}, then run `agentctl "
        "resolve --by <user>` only after an unambiguous confirmation. Add "
        "`--skip-solved-marker` unless the external ticket tag is authorized. Include "
        "the agent-proposed 1-5 quality rating as the first resolution option "
        "(see leaves/quality-regression-investigation.md)."
    )


def publication_reminder(missing: list[str], *, at_resolution_gate: bool) -> str:
    phases = ", ".join(missing)
    if at_resolution_gate:
        return (
            "[tracker-publish-reminder] The session is at the resolution gate and "
            f"the tracker plugin still needs a record for {phases}. "
            "`agentctl resolve` will be BLOCKED until these phases are addressed. "
            "Record actual authorized posts via `agentctl plugin-record --plugin tracker --phase <p>`. "
            "For an out-of-scope phase add `--skipped --note <why>` without posting. "
            "Use `--skip-solved-marker` at resolution unless labeling the ticket is authorized."
        )
    return (
        "[tracker-publish-reminder] The tracker plugin is active with "
        f"phase(s) still to record: {phases}. Only publish within the authorized "
        "reporting scope. Record actual publications via `agentctl "
        "plugin-record --plugin tracker --phase <p>`. For out-of-scope phases "
        "record a skip with `--skipped --note <why>`."
    )


def experience_reminder(missing: list[str], *, at_resolution_gate: bool) -> str:
    phases = ", ".join(missing)
    if at_resolution_gate:
        return (
            "[experience-record-reminder] The session is at the resolution gate and "
            f"the experience leaf flow is incomplete — missing phase(s): {phases}. "
            "`agentctl resolve` will be BLOCKED until `searched` AND "
            "(`recorded` OR `skipped`) are recorded. "
            "Run `record-experience.py search <keywords>` first, then either "
            "`agentctl plugin-record --plugin experience --phase recorded` or "
            "`agentctl plugin-record --plugin experience --phase skipped --note <reason>`."
        )
    return (
        "[experience-record-reminder] The experience leaf flow has "
        f"incomplete phase(s): {phases}. Before the task closes, run "
        "`record-experience.py search <keywords>` to check for an existing "
        "leaf, then record or skip via `agentctl plugin-record --plugin "
        "experience --phase <searched|recorded|skipped>` (skip needs --note)."
    )


def unpublished_phases(bag: Mapping | None) -> list[str]:
    """Reporting phases without either a publication record or a documented skip."""
    if bag is None:
        return []
    published = bag.get("published_phases") or {}
    return [p for p in PUBLICATION_PHASES if p not in published]


def missing_experience_phases(bag: Mapping) -> list[str]:
    """Phases not yet recorded. Empty list means the flow is complete."""
    phases = []
    if not bag.get("searched"):
        phases.append("searched")
    if not (bag.get("recorded") or bag.get("skipped")):
        phases.append("recorded|skipped")
    return phases


def plan_is_missing(state: Mapping) -> bool:
    """A substantive task that has a route and no plan: its next step is not a stage."""
    return (state.get("node") == "ROUTED" and state.get("weight_class") == "SUBSTANTIVE"
            and not state.get("plan_path"))


def stages_settled(state: Mapping) -> bool:
    stages = state.get("stages") or []
    return bool(stages) and all(
        ((s.get("outcome") or {}).get("status") or s.get("status")) in ("PASSED", "SKIPPED")
        for s in stages
    )


def landing_pending(state: Mapping) -> bool:
    """The landing moment: every stage is settled and verify-final has not run."""
    return state.get("node") == "VERIFYING" and stages_settled(state)


def resolution_open(state: Mapping) -> bool:
    return state.get("node") == "RESOLUTION" and not (state.get("resolution") or {}).get("passed")


def landing_waived(state: Mapping) -> bool:
    waiver = state.get("landing_waiver")
    return isinstance(waiver, str) and bool(waiver.strip())


def delivery_dir(state: Mapping, cwd: str) -> str:
    """The tree the work lands from: the one the plan declares, or `cwd` when it declares none
    that exists. A Core delivery may be driven from an unrelated project."""
    for key in ("delivery_worktree", "repo_root"):
        declared = state.get(key)
        if declared and Path(declared).is_dir():
            return declared
    return cwd


class Reminder(NamedTuple):
    about: frozenset[str]
    """What is owed. The text about one debt changes with the node; the debt does not."""
    text: str


def due(state: Mapping, host: Host, ask_marker: str) -> list[Reminder]:
    """Every reminder the engine owes in this state, in the order the work is done."""
    if state.get("node") in ("RESOLVED", "CLOSED"):
        return []
    plugins = state.get("plugins") or {}
    settled = stages_settled(state)
    approved = bool((state.get("approval") or {}).get("passed"))
    closing = resolution_open(state)
    found = []
    phases = [p for p in unpublished_phases(plugins.get("tracker"))
              if (approved if p == "plan" else settled)]
    if phases:
        found.append(Reminder(frozenset(f"publish {p}" for p in phases),
                              publication_reminder(phases, at_resolution_gate=closing)))
    if settled and "experience" in plugins:
        records = missing_experience_phases(plugins["experience"])
        if records:
            found.append(Reminder(frozenset(f"experience {r}" for r in records),
                                  experience_reminder(records, at_resolution_gate=closing)))
    if landing_pending(state) and not landing_waived(state):
        found.append(Reminder(frozenset({"landing"}), landing_reminder(host, ask_marker)))
    if closing:
        found.append(Reminder(frozenset({"closing"}), closing_reminder(host, ask_marker)))
    return found


def newly_due(before: list[Reminder], after: list[Reminder]) -> list[Reminder]:
    known = frozenset().union(*(r.about for r in before))
    return [r for r in after if not r.about <= known]


class Ask(Protocol):
    def __call__(self, argv: list[str], expected: tuple[int, ...] = (0,)) -> str | None:
        """The stripped output of a command that ended with 0, else None. `expected` lists the
        exit codes that are an answer; any other end means nobody answered."""


def landable_advice(ask: Ask, checker: list[str], repo_dir: str, host: Host) -> str | None:
    """`checker` runs land-branch.py, which answers 0 for a branch that can land and 2 for not."""
    if ask([*checker, "--check", "-C", repo_dir], (0, 2)) is None:
        return None
    return landable_text(host)


def unpushed_advice(ask: Ask, repo_dir: str, host: Host) -> str | None:
    """A personal branch ahead of its upstream, or one with commits and no upstream."""
    git = ["git", "-C", repo_dir]
    branch = ask([*git, "rev-parse", "--abbrev-ref", "HEAD"])
    if not branch or branch == "HEAD" or SHARED_BRANCH.match(branch):
        return None
    upstream = ask([*git, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], (0, 128))
    ahead = ask([*git, "rev-list", "--count", "@{u}..HEAD" if upstream else "HEAD"])
    return unpushed_text(host) if ahead and ahead.isdigit() and int(ahead) > 0 else None


def leftover_advice(ask: Ask, repo_dir: str, trunk: str, remote: str) -> str | None:
    """Personal branches already reachable from the local copy of <remote>/<trunk>. Without a
    fetch that copy can be old, and a branch merged since is missed."""
    git = ["git", "-C", repo_dir]
    leftovers = []
    for branch in (ask([*git, "for-each-ref", "--format=%(refname:short)", "refs/heads"]) or "").split():
        if branch == trunk or SHARED_BRANCH.match(branch):
            continue
        if ask([*git, "merge-base", "--is-ancestor", branch, f"{remote}/{trunk}"], (0, 1)) is not None:
            leftovers.append(branch)
        if len(leftovers) >= MAX_NAMED_LEFTOVERS:
            break
    if not leftovers:
        return None
    return MERGED_LEFTOVER_ADVICE.format(trunk=trunk, branches=", ".join(leftovers))


def direct_push_advice(repo_dir: str, core_root: Path, may_push: Callable[[], bool]) -> str | None:
    """`core_root` is the Core checkout; a session often works in a directory under it."""
    if not Path(repo_dir).resolve().is_relative_to(core_root.resolve()) or not may_push():
        return None
    return DIRECT_PUSH_ADVICE


def branch_advice(repo_dir: str, landable: Callable, unpushed: Callable,
                  leftover: Callable, direct_push: Callable,
                  on_error: Callable[[], None] = lambda: None) -> list[str]:
    """The advice in its fixed order. A branch that can land needs no advice to push it. One that
    breaks takes no other with it, and `on_error` hears of it."""
    def best_effort(advise: Callable[[str], str | None]) -> str | None:
        try:
            return advise(repo_dir)
        except Exception:
            on_error()
            return None

    found = [best_effort(landable) or best_effort(unpushed),
             best_effort(leftover), best_effort(direct_push)]
    return [advice for advice in found if advice]
