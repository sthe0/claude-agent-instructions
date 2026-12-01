"""Pure task-weight classification and routing.

No filesystem, no state mutation — given signals + thresholds, decide the weight
class and the route. The thresholds come from config.md (small-change-max-lines,
substantive-wall-clock-min); the rules mirror CLAUDE.md § Classify task weight.

Overrides that are NOT size-derived (mirroring the prose):
  - a tracker key (ABC-123) forces SUBSTANTIVE — the ticket boundary is the scope
    boundary, regardless of apparent size.

Exemption: an external effect whose exact payload the user approved verbatim
(``payload_approved`` names that approval) is not a substantive signal — the
approval already is the gate the spine would add. Whether the approval covers
these exact bytes is the model's perception; the flag makes that call explicit
and records it in the reasons.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import inline_class
from .config import Thresholds
from .state import Route, WeightClass

TRACKER_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")


@dataclass
class Signals:
    is_chat: bool = False
    changed_lines: int = 0
    cohesive: bool = True
    wall_clock_min: int = 0
    tracker_key: str | None = None
    architectural: bool = False
    external_effect: bool = False
    payload_approved: str = ""
    new_dependency: bool = False
    public_api_change: bool = False


@dataclass
class Classification:
    weight_class: str
    route: str
    reasons: list[str] = field(default_factory=list)


ROUTE_BY_WEIGHT = {
    WeightClass.CHAT.value: Route.DIRECT.value,
    WeightClass.SMALL_CHANGE.value: Route.IN_THREAD.value,
    WeightClass.SUBSTANTIVE.value: Route.SPAWN.value,
}

# ---------------------------------------------------------------------------
# Action-level side-effect classification
# ---------------------------------------------------------------------------

READONLY_BASH: set[str] = {
    "ls", "head", "tail", "cat", "less", "more", "wc", "stat", "file",
    "tree", "du", "df", "grep", "rg", "echo", "printf", "jq",
    "realpath", "readlink", "which", "whoami", "date", "pwd", "env", "printenv",
    # awk/sed/find are deliberately ABSENT: each can be argument-dependently
    # writing (awk `print > "file"`, sed `-i`, find `-exec`) in a way this
    # coarse verb-only classifier cannot see — agentctl/tool_contracts.py's
    # resolve_command() is the reviewed, argument-aware resolver for these.
    # A digest over bytes already readable is as side-effect-free as `cat`, and the
    # engine's own plan-review gate REQUIRES a reviewer-computed sha256 — without a
    # hashing verb here (and the matching settings/base.json entry) that gate demands
    # an attestation the spawn mechanism cannot produce. Both spellings: `shasum` on
    # macOS, `sha256sum` from coreutils elsewhere.
    "shasum", "sha256sum",
    "python3",  # classify_action returns "unknown" for python3; caller applies READONLY_PYTHON3
}
READONLY_GIT: set[str] = {
    "status", "log", "diff", "show", "branch", "remote", "config", "rev-parse",
    "ls-files", "blame",
}
READONLY_ARC: set[str] = {"info", "status", "log", "diff", "show", "branch", "grep"}

MCP_READONLY_PREFIXES = ("get", "list", "search", "describe")

_MUTATING_BASH: set[str] = {
    "rm", "mv", "cp", "mkdir", "rmdir", "touch", "chmod", "chown",
    "dd", "tee", "curl", "wget", "push", "kill",
}


def classify_action(
    tool: str, verb: str | None = None, subverb: str | None = None
) -> str:
    """Return 'side-effect-free' / 'needs-approval' / 'unknown' for a tool call.

    Verb semantics live here; settings.json string syntax (`:*` stripping,
    python3 arg patterns) is the caller's responsibility.
    """
    if tool in {"Read", "Grep", "Glob", "WebSearch", "WebFetch"}:
        return "side-effect-free"
    if tool in {"Edit", "Write", "NotebookEdit"}:
        return "needs-approval"
    if tool.startswith("mcp__"):
        method = tool.rsplit("__", 1)[-1].lower()
        if method.startswith(MCP_READONLY_PREFIXES) or "search" in method:
            return "side-effect-free"
        return "unknown"
    if tool == "Bash":
        if verb == "git":
            return "side-effect-free" if subverb in READONLY_GIT else "needs-approval"
        if verb == "arc":
            return "side-effect-free" if subverb in READONLY_ARC else "needs-approval"
        if verb == "python3":
            return "unknown"  # arg-level refinement (READONLY_PYTHON3) stays with the caller
        if verb in READONLY_BASH:
            return "side-effect-free"
        if verb in _MUTATING_BASH:
            return "needs-approval"
        return "unknown"
    return "unknown"


SIZE_FLAGS = {
    "not cohesive": "cohesive",
    "architectural": "architectural",
    "external effect": "external_effect",
    "new dependency": "new_dependency",
    "public api change": "public_api_change",
}


def above_threshold(
    declared_size: int | None,
    size_flags: "list[str] | tuple[str, ...]",
    expected_minutes: int | None,
    thr: Thresholds,
) -> bool:
    """Whether a work item declaring this size is above the line the substantive class draws:
    `classify` over the declared signals, with no constant of its own. `declared_size` is
    hand-written production lines, `expected_minutes` the wall-clock estimate, and each flag
    one of SIZE_FLAGS (a flag outside them is no signal here; the submission seam refuses it)."""
    sig = Signals(changed_lines=declared_size or 0, wall_clock_min=expected_minutes or 0)
    for flag in size_flags:
        attr = SIZE_FLAGS.get(str(flag).strip().lower())
        if attr == "cohesive":
            sig.cohesive = False
        elif attr:
            setattr(sig, attr, True)
    return classify(sig, thr).weight_class == WeightClass.SUBSTANTIVE.value


def recorded_above(weight_class: "str | None") -> bool:
    """Whether the class a session recorded at its `classify` is above the line: substantive.
    The signals behind a recorded class are not kept, so this reads the class and nothing else;
    it is the one reader of a recorded class as a size, the sibling of `above_threshold` for
    declared signals."""
    return weight_class == WeightClass.SUBSTANTIVE.value


def classify(sig: Signals, thr: Thresholds) -> Classification:
    reasons: list[str] = []

    if sig.tracker_key and TRACKER_KEY_RE.match(sig.tracker_key):
        reasons.append(f"tracker key {sig.tracker_key} -> substantive (ticket = scope boundary)")
        return Classification(WeightClass.SUBSTANTIVE.value, Route.SPAWN.value, reasons)

    if sig.is_chat:
        reasons.append("chat: no file changes -> direct answer, terminal at ROUTED")
        return Classification(WeightClass.CHAT.value, Route.DIRECT.value, reasons)

    substantive_signals = []
    if sig.architectural:
        substantive_signals.append("architectural decision")
    if sig.external_effect and sig.payload_approved.strip():
        reasons.append(
            "external effect not substantive: the user approved its exact payload verbatim "
            f"({sig.payload_approved.strip()})"
        )
    elif sig.external_effect:
        substantive_signals.append("external/irreversible effect")
    if sig.new_dependency:
        substantive_signals.append("new dependency")
    if sig.public_api_change:
        substantive_signals.append("public-API change")
    if not sig.cohesive:
        substantive_signals.append("not one cohesive change")
    if not inline_class.lines_within_bound(sig.changed_lines, thr.small_change_max_lines):
        substantive_signals.append(inline_class.size_signal(sig.changed_lines, thr.small_change_max_lines))
    if sig.wall_clock_min >= thr.substantive_wall_clock_min:
        substantive_signals.append(
            f"{sig.wall_clock_min}min (>= substantive-wall-clock-min={thr.substantive_wall_clock_min})"
        )

    if substantive_signals:
        reasons.extend(substantive_signals)
        weight = WeightClass.SUBSTANTIVE.value
    else:
        reasons.append(inline_class.small_change_reason(thr.small_change_max_lines))
        weight = WeightClass.SMALL_CHANGE.value

    return Classification(weight, ROUTE_BY_WEIGHT[weight], reasons)
