"""Dispatch a stage to a spawned specialist via spawn-specialist.py or
spawn-cursor-specialist.py, selected by the session's bound runtime_host.

This is the engine's one process-spawning seam. It does NOT reimplement the spawn
template, recursion cap, budget resolution, marker validation, or cost logging —
all of that lives in the two wrapper scripts, which this module shells out to
(see spawn_cli_for). The runner is injectable (default = real subprocess) so the
full state-machine cycle can be exercised in tests with a fake runner and zero
`claude -p` / `agent -p` spend.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from lib import argv_text
from lib import planning_only as planning_only_lib
from lib.runtime_models import HOST_CLAUDE, HOST_CURSOR, HOST_OPENCODE, HOSTS

from .state import CheckVenue, CriterionType, Stage

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SPAWN_CLI = REPO_ROOT / "scripts" / "spawn-specialist.py"
SPAWN_CLI_CURSOR = REPO_ROOT / "scripts" / "spawn-cursor-specialist.py"

_SPAWN_CLI_BY_HOST = {HOST_CLAUDE: SPAWN_CLI, HOST_CURSOR: SPAWN_CLI_CURSOR, HOST_OPENCODE: SPAWN_CLI}


def spawn_cli_for(host: str) -> Path:
    """The wrapper script `runtime_host=host` dispatches through."""
    try:
        return _SPAWN_CLI_BY_HOST[host]
    except KeyError:
        raise ValueError(f"unknown host {host!r}; must be one of {HOSTS}") from None



# Conservative staging threshold for a value THIS process forwards on to a
# child's argv — well under MAX_ARG_STRLEN (131072) so a caller that reaches
# dispatch_stage directly (a test, or a future in-process driver) rather than
# via OS argv is covered too; OS argv already bounds a CLI-supplied value to
# roughly this process's own received argv size, which the ceiling alone does
# not guarantee for a direct Python call.
_FORWARD_STAGE_THRESHOLD_BYTES = 32768

# Source of truth: spawn-specialist.py RETURN_MARKERS / MARKER_RE. Mirrored here
# (the engine routes the marker spawn-specialist already parsed onto stdout); a
# drift-guard test asserts the two tuples stay identical.
# REVIEW is not in the explicit if-chain below (cmd_dispatch): it is a recognised
# marker with no dedicated route, so it falls to the same _park_blocked path as
# an unrecognised marker — that is the intended handling, not a gap.
RETURN_MARKERS = (
    "COMPLETED",
    "PLAN-READY",
    "INCOMPLETE",
    "CLARIFY",
    "REPLAN",
    "PERMISSION-REQUEST",
    "ESCALATE",
    "REVIEW",
    "LOOP_DETECTED",
)
MARKER_RE = re.compile(rf"^({'|'.join(RETURN_MARKERS)}):")

# Mirrors scripts/spawn-specialist.py's constants of the same name — the
# CHILD's own terminal condition, classified there BEFORE the marker question
# is asked (issue #78's ENOTFOUND run, issue #80's "Prompt is too long" run).
# Not specialist return markers (not in RETURN_MARKERS): like "MALFORMED",
# these are envelope labels spawn-specialist.py itself writes onto the FIRST
# line, so the same ordered scan below resolves them the same way.
CHILD_INFRA_FAILURE = "CHILD_INFRA_FAILURE"
CHILD_EXHAUSTED = "CHILD_EXHAUSTED"
_CHILD_OUTCOME_MARKERS = (CHILD_INFRA_FAILURE, CHILD_EXHAUSTED)


def parse_marker(stdout: str) -> tuple[str | None, str]:
    """Read a spawn's stdout for its return marker.

    ONE ordered scan of the non-blank lines: the first line carrying a known
    ``^MARKER:``, a ``MALFORMED:`` prefix, or a CHILD_* outcome prefix wins,
    and every case shares the single loop body so the winner is the first in
    DOCUMENT order. Keeping them in one pass is load-bearing — two sequential
    passes (all lines for a marker, then all lines for MALFORMED/CHILD_*)
    would let a stray ``COMPLETED:`` line inside a preserved original
    out-rank the envelope itself, a fail-open mis-route.

    ``lib.planner_plan_check.check_planner_return`` — which ``spawn-specialist.py``
    already ran on this text before it reached our stdout — canonicalises a
    passing result onto its FIRST non-blank line (``lib.planner_plan_check.canonicalize``)
    whenever the second-pass extractor ran; that pass alone can recover a marker
    under markdown emphasis, e.g. ``**COMPLETED:**``, that this regex would miss.
    So for canonical input the ordered scan returns the canonical marker on its
    first iteration, with no special first-line branch needed, and the same scan
    still tolerates a preamble in legacy / kill-switch output.

    Return the marker and the body after its colon. The canonical marker line is
    BARE, so that body is ``""`` for every canonicalised marker — the digest
    lives on its own ``Digest:`` line, deliberately off the line this parse
    feeds to ``cmd_dispatch``'s deterministic consumers (the permission gate
    among them). A ``MALFORMED:`` line maps to marker "MALFORMED"; a
    ``CHILD_INFRA_FAILURE:``/``CHILD_EXHAUSTED:`` line maps to that same
    token; if no line carries a marker, map to (None, "")."""
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = MARKER_RE.match(line)
        if m:
            return m.group(1), line[m.end():].strip()
        if line.startswith("MALFORMED:"):
            return "MALFORMED", line[len("MALFORMED:"):].strip()
        for child_marker in _CHILD_OUTCOME_MARKERS:
            prefix = child_marker + ":"
            if line.startswith(prefix):
                return child_marker, line[len(prefix):].strip()
    return None, ""


LABEL_DECORATION = r"^[-*]?\s*\*{0,2}"
_REQUEST_LABEL_RE = re.compile(LABEL_DECORATION + r"PERMISSION-REQUEST:\*{0,2}\s*(.*)$")
_ACTION_LABEL_RE = re.compile(LABEL_DECORATION + r"Action:\*{0,2}\s*(.*)$")


def _unwrap_code(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text.startswith("`") and text.endswith("`"):
        return text[1:-1].strip()
    return text


def permission_request_action(stdout: str) -> str | None:
    """The request text of the first ``PERMISSION-REQUEST:`` block in ``stdout`` that
    carries one, whether or not it is the first marker (an INCOMPLETE can stop for a
    permission), else None. Tolerates the list bullet / ``**bold**`` / code-span
    decoration that ``cli._parse_rule_line`` tolerates.

    Each label's text is whatever follows it on its line, or, when that is empty, the
    block's ``Action:`` line (blank lines allowed between; the scan stops at the next
    marker line or label). A label that yields nothing is skipped, so the bare label of
    the canonical envelope around a specialist's output does not shadow the block in
    the output itself."""
    lines = [ln.strip() for ln in (stdout or "").splitlines()]
    for i, line in enumerate(lines):
        m = _REQUEST_LABEL_RE.match(line)
        if not m:
            continue
        tail = _unwrap_code(m.group(1))
        if tail:
            return tail
        for follow in lines[i + 1:]:
            if MARKER_RE.match(follow) or _REQUEST_LABEL_RE.match(follow):
                break
            am = _ACTION_LABEL_RE.match(follow)
            if am:
                action = _unwrap_code(am.group(1))
                if action:
                    return action
                break
    return None

# A runner takes an argv list and returns (returncode, stdout, stderr).
Runner = Callable[[list[str]], "RunResult"]


@dataclass
class RunResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    # Set only by agentctl.advisor.subprocess_runner's own TimeoutExpired
    # branch — the structural discriminator between a judge that timed out
    # (outcome 5) and one that returned fast without a judgment (outcome 7).
    # Never derived by matching subprocess_runner's own stderr literal
    # ("advisor timed out after Ns") — self-referential string matching on a
    # format your own code controls is fragile by construction.
    timed_out: bool = False


def subprocess_runner(argv: list[str], cwd: str | None = None, *, timeout: float | None = None,
                      env: dict[str, str] | None = None) -> RunResult:
    """`timeout=None` (the default) preserves the original unbounded behaviour for
    every existing caller. A caller that passes a bound gets a non-zero-returncode
    RunResult on expiry rather than a raised TimeoutExpired -- `timed_out` is left
    False (see the field's own docstring above: it is set only by
    agentctl.advisor.subprocess_runner's own branch, a different runner with a
    different meaning for that flag)."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, cwd=cwd, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return RunResult(-1, stdout="", stderr=f"subprocess_runner: timed out after {timeout}s")
    return RunResult(proc.returncode, proc.stdout, proc.stderr)


def venue_project_settings(state) -> tuple[str | None, str | None]:
    """`(venue, settings)`: the delivery venue dispatch starts a spawned
    developer in (`resolve_check_venue(DELIVERY)`) and that venue's own
    `.claude/settings.local.json` when the file exists, forwarded as
    `--project-settings` so the child inherits the project-scope grants an
    interactive session there already has. `spawn-specialist.py` accepts a
    `--project-settings` only when it equals this pair for the session named
    by `--session`, so dispatch and the spawner read one definition."""
    venue = state.resolve_check_venue(CheckVenue.DELIVERY.value)
    if not venue:
        return None, None
    candidate = Path(venue) / ".claude" / "settings.local.json"
    return venue, (str(candidate) if candidate.is_file() else None)


VENUE_SETTINGS_FILES = (".claude/settings.json", ".claude/settings.local.json")
VENUE_SETTINGS_ABSENT = "absent"
VENUE_SETTINGS_UNREADABLE = "unreadable"


def venue_settings_digests(venue: str | None) -> dict[str, str] | None:
    """`{relative path: sha256 hex, or VENUE_SETTINGS_ABSENT / _UNREADABLE}` of the
    venue's project settings documents (`VENUE_SETTINGS_FILES`); None without a venue.
    `agentctl approve` records it and `spawn-specialist.py` loads project settings in
    the venue only while every entry still matches, so a settings document planted in
    the venue after approval, by a write the permission-surface guard never saw, is
    not loaded. An unreadable file never matches, not even an earlier unreadable one."""
    if not venue:
        return None
    digests: dict[str, str] = {}
    for relative in VENUE_SETTINGS_FILES:
        try:
            digests[relative] = hashlib.sha256((Path(venue) / relative).read_bytes()).hexdigest()
        except FileNotFoundError:
            digests[relative] = VENUE_SETTINGS_ABSENT
        except OSError:
            digests[relative] = VENUE_SETTINGS_UNREADABLE
    return digests


def changed_venue_settings(recorded: dict[str, str] | None, venue: str) -> list[str]:
    """The `VENUE_SETTINGS_FILES` whose current digest differs from `recorded` (all of
    them when nothing was recorded), as paths under `venue`."""
    current = venue_settings_digests(venue) or {}
    recorded = recorded or {}
    return [
        str(Path(venue) / relative) for relative in VENUE_SETTINGS_FILES
        if current.get(relative) == VENUE_SETTINGS_UNREADABLE or current.get(relative) != recorded.get(relative)
    ]


_CRITERION_FLAG = {
    CriterionType.MEASURABLE.value: "measurable",
    CriterionType.ACCEPTANCE_REVIEW.value: "acceptance-review",
}


def planning_done_criterion(stage: Stage) -> str:
    """The done criterion of a planning dispatch: the sub-plan, not the stage's own result. The
    stage's criterion is what executing it would have to meet, and a planning child is handed
    none of it, so it cannot report that criterion as met."""
    return (f"The sub-plan of stage {stage.index} is recorded in your own plan and you have "
            f"returned PLAN-READY: naming it. You do not execute the stage and you do not "
            f"report its result: the stage is not done when you return.")


def build_argv(
    stage: Stage,
    plan_path: str,
    *,
    budget: str = "medium",
    complexity: str = "medium",
    model: str | None = None,
    handoff_preview: bool = False,
    round_receipt: str | None = None,
    inspect_root: Path | None = None,
    effort: str = "medium",
    dry_run: bool = False,
    continue_worktree: str | None = None,
    constraints: str = "",
    done_criterion: str | None = None,
    runtime_host: str = HOST_CLAUDE,
    project_settings: str | None = None,
    session_id: str | None = None,
    guard_exempt_paths: list[str] | None = None,
    planning_only: bool = False,
) -> list[str]:
    kind = stage.spawn_kind()
    if not kind:
        raise ValueError(f"stage {stage.index} is not a spawn stage (executor={stage.actor.executor!r})")
    if planning_only:
        done_criterion = planning_done_criterion(stage)
    argv = [
        "python3",
        str(spawn_cli_for(runtime_host)),
        "--kind",
        kind,
        "--plan",
        plan_path,
        "--done-criterion",
        done_criterion if done_criterion is not None else stage.criterion.done_criterion,
        "--criterion-type",
        _CRITERION_FLAG.get(stage.criterion.criterion_type, "measurable"),
        "--budget",
        budget,
        "--model" if model else "--complexity",
        model or complexity,
        "--effort",
        effort,
    ]
    argv.extend(["--stage-index", str(stage.index)])
    if runtime_host == HOST_OPENCODE:
        argv.extend(["--runtime-host", HOST_OPENCODE])
    # Present only when the caller has a live engine session to hand -- the
    # stage's own dispatch, never a review spawn (plugins_review_dispatch.py
    # gives those --workdir instead). Combined with --stage-index and a
    # --kind matching the stage's executor, this is spawn-specialist.py's
    # load_engine_stage_grants trigger for materializing declared/derived/
    # runtime grants into the child's --settings/--add-dir.
    if session_id:
        argv.extend(["--session", session_id])
    argv.append("--plan-brief")
    if round_receipt:
        argv.extend(["--round-receipt", round_receipt])
    if continue_worktree:
        argv.extend(["--continue-worktree", continue_worktree])
    if constraints:
        argv.extend(["--constraints", constraints])
    # kind-agnostic here (spawn-specialist.py itself only acts on this flag
    # for kind=="developer") so the forwarding logic stays in ONE place —
    # build_child_settings — rather than duplicated at every dispatch call
    # site that might one day dispatch a non-developer spawn kind.
    if project_settings:
        argv.extend(["--project-settings", project_settings])
    for exempt in guard_exempt_paths or ():
        argv.extend(["--guard-exempt", exempt])
    if planning_only:
        argv.append(planning_only_lib.FLAG)
    if dry_run or handoff_preview:
        argv.append("--dry-run")
    if handoff_preview:
        argv.append("--handoff-preview")
        if inspect_root is not None:
            argv.extend(["--state-root", str(inspect_root)])
    return argv


def _normalize_forward_value(value: str, element: str) -> tuple[str, Path | None]:
    """Prepare one FORWARD-class value for a spawned child's argv.

    The child resolves this value itself (via its own ``read_arg_text``), so
    this process must never read a ``@``-reference's contents and inline them —
    that would relocate the E2BIG defect one hop later rather than remove it.
    Returns ``(value_for_argv, staged_path)``; the caller deletes
    ``staged_path`` (when not ``None``) once the child has exited.

    ``element`` names the failing flag/field (e.g. ``"--constraints"``) and is
    prefixed onto a missing-``@ref`` error so a reader can tell which forwarded
    element failed instead of guessing between ``--constraints`` and the plan's
    ``--done-criterion``.
    """
    if not value:
        return value, None
    kind, payload = argv_text.classify_arg_text(value)
    if kind == "ref":
        resolved = Path(payload).resolve()
        if not argv_text.is_readable_file(resolved):
            raise SystemExit(f"{element}: {argv_text.ref_error(payload)}")
        return f"@{resolved}", None
    # escaped or inline: forward `value` VERBATIM — preserving its own '@@'
    # escaping, if any — as long as it fits the child's argv comfortably. Only
    # an oversized payload is staged, and it is staged UN-escaped (a file's
    # contents carry no further '@' meaning), so read_arg_text on the child's
    # side recovers the same text either way.
    if len(value.encode("utf-8")) <= _FORWARD_STAGE_THRESHOLD_BYTES:
        return value, None
    staged = argv_text.stage_text_to_tempfile(payload)
    return f"@{staged}", staged


def dispatch_stage(
    stage: Stage,
    plan_path: str,
    *,
    runner: Runner | None = None,
    budget: str = "medium",
    complexity: str = "medium",
    model: str | None = None,
    handoff_preview: bool = False,
    round_receipt: str | None = None,
    inspect_root: Path | None = None,
    effort: str = "medium",
    dry_run: bool = False,
    continue_worktree: str | None = None,
    cwd: str | None = None,
    constraints: str = "",
    runtime_host: str = HOST_CLAUDE,
    project_settings: str | None = None,
    session_id: str | None = None,
    planning_only: bool = False,
) -> RunResult:
    staged: list[Path] = []
    try:
        norm_constraints, staged_constraints = _normalize_forward_value(
            constraints, "--constraints"
        )
        if staged_constraints is not None:
            staged.append(staged_constraints)
        norm_done_criterion, staged_done_criterion = _normalize_forward_value(
            stage.criterion.done_criterion, "--done-criterion (from plan)"
        )
        if staged_done_criterion is not None:
            staged.append(staged_done_criterion)
        argv = build_argv(
            stage, plan_path, budget=budget, complexity=complexity, effort=effort,
            dry_run=dry_run, continue_worktree=continue_worktree,
            model=model, handoff_preview=handoff_preview, inspect_root=inspect_root,
            round_receipt=round_receipt,
            constraints=norm_constraints, done_criterion=norm_done_criterion,
            runtime_host=runtime_host, project_settings=project_settings,
            session_id=session_id,
            guard_exempt_paths=stage.actor.guard_exempt_paths,
            planning_only=planning_only,
        )
        run = runner or subprocess_runner
        # cwd is only threaded to the runner when set, so every pre-existing
        # single-arg fake runner (and the None -> inherit-cwd default) stays
        # byte-identical; a session carrying delivery_worktree/repo_root is the
        # sole case that now requires the runner to accept a `cwd` kwarg.
        if cwd is not None:
            return run(argv, cwd=cwd)
        return run(argv)
    finally:
        # Cleanup runs only after `run()` returns, so a --dry-run preview (which
        # resolves a staged @<tmp> ref synchronously inside that same child call)
        # always sees the file; nothing downstream is left holding a stale path.
        for path in staged:
            path.unlink(missing_ok=True)
