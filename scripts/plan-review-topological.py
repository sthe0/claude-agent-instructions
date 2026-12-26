#!/usr/bin/env python3
"""Drive a topological plan review: one thinker spawn per unit and per base-service pair, level by level.

Difficulty removed: a plan too large for one whole-plan review spawn has no single
command that walks every unit and reliance pair, records each verdict and composes the
pass; the operator would hand-run `plan-review-walk`, one `spawn-specialist.py
--review-topo` per unit or pair and one `plan-review` per verdict, and could neither
see what the review cost nor whether the reviewers ever pulled the service file.

The driver orchestrates and never judges. Order and readiness come from
`agentctl plan-review-walk`, verdicts are recorded and composed by `agentctl`, and the
only text it parses is the fixed protocol tokens of a review. Within a level the
units (`unit:base`, `unit:<n>`) are reviewed before the pairs. A unit or pair that
already has a record is re-reviewed with `agentctl plan-review-pair-history` handed to
the spawner (`--review-topo-history`). Cost, duration and pull counts are printed as
telemetry; nothing is gated on them.

An order draft (a file with no stages) is walked as `unit:base` alone and its verdict is
recorded with scope `order`. When `agentctl status` reports an agreed order understanding,
its digest is forwarded to every `unit:base` and `base-<s>` spawn of a staged walk
(`--agreed-understanding`); an order-draft walk has no agreement to be judged against and
forwards none.

  plan-review-topological.py (--session <sid> | --own) --plan <plan.toml>
      [--complexity low|medium|high | --model <m>] [--dry-run] [--early-stop]
      [--parallel <k>] [--pairs <p,...>] [--ledger <path>]
      [--expect-sha256 <digest>] [--retry-revise]

Own mode (`--own`, a linked child's contour): the session is the one
`AGENTCTL_OWN_SESSION` names, which must be set and non-empty; `--session` is optional
and must match it, `--ledger` is refused, and every engine call goes through
`agentctl-own.py` -- the child's channel -- without a `--session`. The reviewers it
spawns are the same unlinked read-only thinkers. The mode is chosen by the flag alone,
never by the environment: `AGENTCTL_OWN_SESSION` set without `--own` is a usage error,
so a child cannot reach base mode.

Output lines: TOPO-PAIR, TOPO-REFUSED, TOPO-CURRENT, TOPO-BLOCKED, TOPO-WAITING, TOPO-DRY,
TOPO-HISTORY-UNAVAILABLE (the history verb failed; the pair is reviewed without it),
TOPO-SUMMARY, COMPOSE. Before its first reviewer the driver runs the engine's submission
check on every plan that is not an order draft, in a dry run as in a real run, and refuses a
plan that fails it; a plan that does not load is left to the engine's walk, which refuses it.
Exit codes: 0 composed pass (or scoped run whose pairs passed),
1 blocked (a revise, stale, missing or waiting pair remains), 2 a TOPO-REFUSED occurred
anywhere in the run, a usage error, a plan that fails the submission check or no working
directory for a reviewer, 3 nothing to review (every pair already current).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agentctl import cli_common, method_statement, plan  # noqa: E402 - protocol tokens are read as plan.X at call time
from agentctl.config import Thresholds, parse_config_md  # noqa: E402
from agentctl.cost import COST_LOG  # noqa: E402
from agentctl.own_contour import OWN_SESSION_ENV  # noqa: E402
from agentctl.render import (  # noqa: E402
    build_site_prompt, stage_description_site_findings, stage_description_site_remarks, topo_unit_refusal,
)
from agentctl.store import FileStateStore  # noqa: E402
from agentctl.submission import submission_violations  # noqa: E402
from lib import config_root, engine_session_binding, review_block  # noqa: E402

SPAWNER = SCRIPTS_DIR / "spawn-specialist.py"
AGENTCTL_CLI = SCRIPTS_DIR / "agentctl-cli.py"
AGENTCTL_OWN = SCRIPTS_DIR / "agentctl-own.py"

SATISFIED = ("current", "override", "held")
DIGEST_RE = re.compile(r"[0-9a-f]{64}")
SUMMARY_MARKER_RE = re.compile(r"\bmarker=(\S+)")
SUMMARY_COST_RE = re.compile(r"\bcost_usd=([0-9.]+)")
SUMMARY_DURATION_RE = re.compile(r"\bduration_ms=(\d+)")
DRY_CHARS_RE = re.compile(r"^# stdin: <prompt (\d+) chars>", re.MULTILINE)
DRY_VIEW_RE = re.compile(r"^TOPO-VIEW: \S+ files=(\S*)", re.MULTILINE)
HISTORY_PLACEHOLDER = "pair-history.json"
CEILING_HINT = "exits: split the pair's plan content or dispatch this pair by hand (user override)"
SUBMISSION_REFUSAL = "the plan fails the engine's submission check"


class TopoRefused(Exception):
    """A pair whose spawn or verdict must not be recorded; the message is the reason."""


@dataclass
class ParsedReview:
    verdict: str
    digest: str
    concerns: list[str]
    questions: list[str] = field(default_factory=list)


@dataclass
class Launched:
    rc: int
    stdout: str
    stderr: str
    log_offset: int
    plan_sha: str
    view_dir: "str | None" = None


@dataclass
class PairResult:
    pair: str
    verdict: str
    digest: str
    cost_usd: "float | None"
    duration_ms: "int | None"
    pulls: "int | None"
    transcript: "str | None"


def emit(line: str) -> None:
    print(line, flush=True)


# --- engine and spawner subprocesses (the seams the tests replace) -------------


def spawn_pair(argv: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run([sys.executable, str(SPAWNER), *argv], capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def run_agentctl(argv: list[str], env: dict, script: Path = AGENTCTL_CLI) -> dict:
    proc = subprocess.run(
        [sys.executable, str(script), *argv], capture_output=True, text=True, env=env
    )
    try:
        directive = json.loads(proc.stdout)
    except ValueError:
        directive = {"ok": False, "detail": (proc.stderr or proc.stdout).strip()[:500], "data": {}}
    return directive


# --- spawn argv ----------------------------------------------------------------


def done_criterion(pair: str) -> str:
    conditions = f"{plan.CONDITION_MARKERS[0].rstrip(':')}-{plan.CONDITION_MARKERS[-1].rstrip(':')}"
    what = f"the unit {pair}" if plan.is_unit_id(pair) else f"the base-service pair {pair}"
    return (
        f"Review {what}: decide conditions {conditions} for this one "
        f"{'unit' if plan.is_unit_id(pair) else 'pair'} "
        f"and answer with the {plan.REVIEW_MARKER} block your starting prompt specifies."
    )


def forwarded_unit_digest(digest: "str | None") -> "str | None":
    # Mutation seam: order_agreement_mutants replaces this to drop the digest.
    return digest


def forwarded_pair_digest(digest: "str | None") -> "str | None":
    # Mutation seam, like forwarded_unit_digest.
    return digest


def forwarded_digest(pair: str, digest: "str | None") -> "str | None":
    """The agreement digest the spawn of `pair` receives: only the reviews that show the
    order (`unit:base` and each `base-<s>` pair) are told what the user agreed."""
    if pair == plan.unit_id(plan.PAIR_BASE_NODE):
        return forwarded_unit_digest(digest)
    if pair.startswith(f"{plan.PAIR_BASE_NODE}-"):
        return forwarded_pair_digest(digest)
    return None


def build_spawn_argv(args, pair: str, plan_path: str, *, dry_run: bool,
                     history_path: "str | None" = None,
                     view_root: "str | None" = None,
                     agreed_understanding: "str | None" = None,
                     condition_session: "str | None" = None,
                     workdir: "str | None" = None) -> list[str]:
    selector = ["--model", args.model] if args.model else ["--complexity", args.complexity or "high"]
    argv = [
        "--kind", "thinker", *selector, "--effort", "high",
        "--review-topo", pair, "--plan", plan_path,
        "--done-criterion", done_criterion(pair), "--criterion-type", "acceptance-review",
        "--declared-size", "0",
    ]
    if workdir is not None:
        argv += ["--workdir", workdir]
    if history_path is not None:
        argv += ["--review-topo-history", history_path]
    if view_root is not None:
        argv += ["--view-root", str(view_root)]
    digest = forwarded_digest(pair, agreed_understanding)
    if digest is not None:
        argv += ["--agreed-understanding", digest]
    if condition_session is not None:
        argv += ["--condition-session", condition_session]
    if dry_run:
        argv.append("--dry-run")
    return argv


NOT_LAUNCHED = ("; the conversation that started the driver is not named "
                "(CLAUDE_CODE_SESSION_ID is unset), so no directory counts as its project")


def reviewer_workdir(session: "str | None", cwd: str) -> "tuple[str | None, str | None]":
    """The directory every reviewer of `session` starts in, and None; or None and the
    reason no directory is available. The project directory of `session` is offered first
    and the driver's own directory `cwd` second, each once; the spawner's own rule decides
    for each whether a specialist may start there, asked with the inputs the spawner's own
    run has: the arguments the driver hands it name no session, and the session whose
    project the spawner compares a directory with is the conversation that started the
    driver, never the session under review."""
    spawner = _spawner_module()
    transcript = engine_session_binding.transcript_for_session(session)
    project = spawner._transcript_root(session, [transcript]) if transcript else None
    launching = os.environ.get("CLAUDE_CODE_SESSION_ID")
    refused = []
    for directory in dict.fromkeys((project, cwd)):
        if directory is None:
            refused.append(f"the project directory of session {session} is unknown")
        elif not os.path.isdir(directory):
            refused.append(f"{directory} does not exist")
        else:
            reason = spawner.user_only_reason(directory, spawner.dispatched_venue(directory, None)[1], launching)
            if reason is None:
                return directory, None
            refused.append(f"{directory}: {reason}" + (NOT_LAUNCHED if not launching else ""))
    return None, f"no working directory for a reviewer of session {session}: " + "; ".join(refused)


def session_submission_terms(session: "str | None") -> dict:
    """The arguments of the submission check that come from the session, as submit-plan reads
    them for the same session: its weight class, whether its plans must mark how each condition
    is secured, and what the stage-order checks need of it. A session the store does not hold
    asks for nothing, so the check then refuses nothing for the session's sake."""
    store = FileStateStore()
    state = store.load(session) if session else None
    if state is None:
        return {"session_weight_class": None, "conditions_securing_required": False}
    return {"session_weight_class": state.weight_class,
            "conditions_securing_required": cli_common._conditions_securing_required(state),
            "stage_order": cli_common._stage_order_context(state, store=store)}


def plan_submission_problems(plan_path: str, session: "str | None") -> list[str]:
    """The engine's submission check on the plan, as submit-plan runs it for `session` with
    the two rules a model judges off, so that no judge runs before the reviewers. Nothing
    for a plan that does not load: the engine's walk refuses it before any reviewer."""
    try:
        doc = plan.load_plan(plan_path)
    except (plan.PlanError, ValueError, OSError):
        return []
    return submission_violations(doc, judge_enabled=False, **session_submission_terms(session))


def _spawner_module():
    spec = importlib.util.spec_from_file_location("spawn_specialist_for_review", SPAWNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reviewer_prompt(plan_path: str, unit_id: str, *, view_root: "str | Path",
                    history_path: "str | None" = None,
                    agreed_understanding: "str | None" = None,
                    condition_session: "str | None" = None) -> str:
    """The full prompt the spawn of `build_spawn_argv` sends to the reviewer of `unit_id`
    (a pair id or `unit:<n>`), whatever its length: the spawner's own assembly, nothing
    spawned and no size ceiling applied."""
    argv = build_spawn_argv(argparse.Namespace(model=None, complexity=None), unit_id, plan_path,
                            dry_run=False, history_path=history_path, view_root=str(view_root),
                            agreed_understanding=agreed_understanding,
                            condition_session=condition_session)
    return _spawner_module().assembled_prompt(argv)


def session_args(sid: "str | None") -> list[str]:
    """`--session <sid>`, or nothing in own mode (`sid` None): the channel places it."""
    return [] if sid is None else ["--session", sid]


def record_argv(sid: "str | None", plan_path: str, pair: str, verdict: str, digest: str,
                concerns: list[str], questions: "list[str] | None" = None, *,
                draft: bool = False, transcript: "str | None" = None) -> list[str]:
    """The `plan-review` record of a verdict: scope `topo:<pair>` for a plan, scope `order`
    (with the reviewer's transcript) for an order draft, whose only review is `unit:base`."""
    scope = "order" if draft else f"topo:{pair}"
    argv = [
        "plan-review", *session_args(sid), "--target", plan_path, "--scope", scope,
        "--reviewer", "thinker", "--verdict", verdict, "--plan-digest", digest,
    ]
    if draft and transcript:
        argv += ["--transcript", transcript]
    for concern in concerns:
        argv += ["--concern", concern]
    for question in questions or []:
        argv += ["--customer-question", question]
    return argv


def field_place_concerns(plan_path: str, pair: str, *, runner=None) -> list[str]:
    """The method-statement reading of the stage descriptions of `pair` (a pair id or `unit:<n>`): each
    description is read as one whole text; a stage that never names its result, that the judge could
    not read or whose title, place or result directs the executor how to do the work becomes a
    `blocking: stage:<n> ...` concern, and a method or how-built remark beside a result still named
    becomes a `note: stage:<n> ...` concern instead, never a block. A plan on an order in the old form
    is not judged and yields none, nor does a file that does not load as a plan (the engine refuses its
    record)."""
    try:
        doc = plan.load_plan(plan_path)
    except plan.PlanError:
        return []
    if not plan.is_two_sided(doc.meta.order):
        return []
    nodes = [plan.parse_unit(doc, pair)] if plan.is_unit_id(pair) else list(plan.parse_pair(doc, pair))
    stages = {int(n) for n in nodes if n != plan.PAIR_BASE_NODE}
    out: list[str] = []
    for stage_index in sorted(stages):
        for finding in stage_description_site_findings(doc, stage_index, runner=runner):
            out.append(plan.format_concern(
                plan.SEVERITY_BLOCKING, "", f"stage:{stage_index} {method_statement.defect_line(finding)}"))
        for line in stage_description_site_remarks(doc, stage_index, runner=runner):
            out.append(plan.format_concern(plan.SEVERITY_NOTE, "", f"stage:{stage_index} {line}"))
    return out


# --- parsing the spawner's output ----------------------------------------------


_classify = review_block.classify_line
_clean_value = review_block.clean_value


def strip_envelope(stdout: str) -> str:
    """The child's original output: canonicalize() prepends a bare marker line and
    Digest:/Plan: lines up to the first blank line, which are not the child's words."""
    lines = stdout.splitlines()
    if not lines or lines[0].strip() != plan.REVIEW_MARKER:
        return stdout
    for i, line in enumerate(lines[1:], start=1):
        if not line.strip():
            return "\n".join(lines[i + 1:])
        if not line.startswith(("Digest:", "Plan:")):
            return stdout
    return stdout


def parse_review_output(stdout: str) -> ParsedReview:
    found = review_block.find_terminal_review_block(strip_envelope(stdout))
    if found is None:
        raise TopoRefused(f"no {plan.REVIEW_MARKER} block with a {plan.VERDICT_MARKER} line")
    if found.digest is None:
        raise TopoRefused(f"no {plan.PLAN_DIGEST_MARKER} line in the review block")
    verdict, digest = found.verdict, found.digest
    if verdict not in ("pass", "revise"):
        raise TopoRefused(f"verdict must be pass or revise, got {verdict!r}")
    if not DIGEST_RE.fullmatch(digest):
        raise TopoRefused(f"{plan.PLAN_DIGEST_MARKER} is not 64 lowercase hex characters: {digest!r}")
    region = found.region
    concerns = _parse_concerns(region, verdict) if verdict == "revise" else _pass_notes(region)
    try:
        questions = found.questions
    except review_block.QuestionFieldError as exc:
        raise TopoRefused(str(exc)) from exc
    return ParsedReview(verdict, digest, concerns, questions)


def _pass_notes(region) -> list[str]:
    """A pass carries `note:` concerns only: a tagged `blocking:` line is refused, an
    untagged condition line is the reviewer's own prose and not a concern."""
    notes = []
    for (kind, value), _ in region:
        if kind != "condition":
            continue
        try:
            tagged = plan.parse_concern(value)
        except plan.ConcernFormatError:
            continue
        if tagged.severity == plan.SEVERITY_BLOCKING:
            raise TopoRefused(f"a pass cannot carry a blocking concern ({value[:80]!r}): "
                              f"write it as {plan.CONCERN_FORM} with `note:`")
        notes.append(value)
    return notes


def _parse_concerns(region, verdict: str) -> list[str]:
    concerns: list[str] = []
    before_close = []
    for entry in region:
        if entry[0][0] == "review":
            break
        before_close.append(entry)
    if not any(kind == "condition" for (kind, _), _ in before_close):
        raise TopoRefused("no condition-prefixed concerns")
    for (kind, value), raw in region:
        if raw.strip().startswith("```"):
            continue
        if kind == "review":
            if value and value != verdict:
                raise TopoRefused("marker disagrees with verdict")
            break
        if kind == "condition":
            concerns.append(value)
        elif not concerns:
            raise TopoRefused("unprefixed concern")
        elif review_block.starts_list_item(raw):
            raise TopoRefused("unprefixed concern")
        else:
            concerns[-1] = f"{concerns[-1]} {_clean_value(raw.strip())}"
    if not concerns:
        raise TopoRefused("no condition-prefixed concerns")
    for concern in concerns:
        try:
            plan.parse_concern(concern)
        except plan.ConcernFormatError as exc:
            raise TopoRefused(str(exc)) from exc
    return concerns


def read_spawn_result(rc: int, stdout: str, stderr: str) -> ParsedReview:
    if rc != 0:
        detail = " ".join(
            " ".join(ln.split()) for ln in stderr.splitlines() if ln.strip().startswith("error:")
        ) or " ".join(stderr.split())[-300:]
        raise TopoRefused(f"spawner exited {rc}: {detail} ({CEILING_HINT})")
    if stdout.lstrip().startswith("MALFORMED:"):
        raise TopoRefused("spawner rejected the child's output (MALFORMED)")
    summary = _summary_line(stderr)
    found = SUMMARY_MARKER_RE.search(summary) if summary else None
    if found is None:
        raise TopoRefused("spawner summary carries no marker= field")
    expected = plan.REVIEW_MARKER.rstrip(":")
    if found.group(1) != expected:
        raise TopoRefused(f"spawner marker={found.group(1)} is not {expected}")
    return parse_review_output(stdout)


def _summary_line(stderr: str) -> "str | None":
    return next((ln for ln in stderr.splitlines() if ln.startswith("spawn-specialist: kind=")), None)


def stderr_transcript(stderr: str) -> "str | None":
    for line in stderr.splitlines():
        if line.startswith("spawn-specialist: transcript="):
            return line.split("=", 1)[1].strip()
    return None


# --- cost and pull telemetry ---------------------------------------------------


def cost_log_size() -> int:
    try:
        return COST_LOG.stat().st_size
    except OSError:
        return 0


def _cost_rows(offset: int) -> list[dict]:
    try:
        data = COST_LOG.read_bytes()[offset:]
    except OSError:
        return []
    rows = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("event") != "refused":
            rows.append(row)
    return rows


def select_cost_row(pair: str, sha: str, transcript: "str | None", offset: int) -> "dict | None":
    if transcript and transcript != "<not-found-within-10s>":
        exact = [r for r in _cost_rows(0) if r.get("transcript_path") == transcript]
        if exact:
            return exact[-1]
    window = [r for r in _cost_rows(offset) if r.get("review_pair") == pair and r.get("plan_sha256") == sha]
    if len(window) > 1:
        raise TopoRefused("ambiguous cost row: more than one spawn row for this pair and plan version")
    return window[0] if window else None


def _under(path: str, root: str) -> bool:
    norm = os.path.normpath(path)
    return norm == root or norm.startswith(root + os.sep)


def _names(text: str, root: str) -> bool:
    return re.search(rf"(?<![\w.\-]){re.escape(root)}(?![\w.\-])", text) is not None


def _touches(tool: str, tool_input: dict, root: str) -> bool:
    if tool == "Read":
        return _under(str(tool_input.get("file_path", "")), root)
    if tool in ("Grep", "Glob"):
        return _under(str(tool_input.get("path", "")), root) or _names(str(tool_input.get("pattern", "")), root)
    if tool == "Bash":
        return _names(str(tool_input.get("command", "")), root)
    return False


def count_pulls(transcript: "str | None", view_dir: str) -> "int | None":
    if not transcript or not os.path.isfile(transcript):
        return None
    root = os.path.normpath(view_dir)
    seen: set = set()
    parsed = 0
    try:
        with open(transcript, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        parsed += 1
        message = record.get("message") if isinstance(record, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            key = block.get("id") or id(block)
            if key not in seen and _touches(block.get("name", ""), block.get("input") or {}, root):
                seen.add(key)
    return len(seen) if parsed or not lines else None


def view_dir_for(plan_path: str, pair: str, view_root: "str | None" = None,
                 condition_decisions=(), history_path: "str | None" = None) -> "str | None":
    """The view directory the reviewer of `pair` (a pair or a unit) is granted, with the
    history files of `history_path` when its history is printed as an index; None when
    there is none (a unit whose history is inline, a plan that does not load, a pair it
    does not have). The directory's name follows the files' bytes, so `condition_decisions`
    are the ones the spawn builds it with."""
    try:
        history = json.loads(Path(history_path).read_text(encoding="utf-8")) if history_path else None
        kind, selector = ("topo-unit", "unit") if plan.is_unit_id(pair) else ("topo-pair", "pair")
        site = build_site_prompt(kind, plan_path, view_root=view_root, history=history, materialize=False,
                                 condition_decisions=condition_decisions, **{selector: pair})
    except (ValueError, OSError, plan.PlanError):
        return None
    return None if site.view_dir is None else str(site.view_dir)


def pair_telemetry(launched: Launched, pair: str) -> tuple["float | None", "int | None", "int | None", "str | None"]:
    stderr_path = stderr_transcript(launched.stderr)
    row = select_cost_row(pair, launched.plan_sha, stderr_path, launched.log_offset)
    if row is not None:
        cost, duration = row.get("cost_usd"), row.get("duration_ms")
    else:
        summary = _summary_line(launched.stderr) or ""
        cost_found, duration_found = SUMMARY_COST_RE.search(summary), SUMMARY_DURATION_RE.search(summary)
        cost = float(cost_found.group(1)) if cost_found else None
        duration = int(duration_found.group(1)) if duration_found else None
    candidates = [stderr_path, row.get("transcript_path") if row else None]
    transcript = next((c for c in candidates if c and os.path.isfile(c)), None)
    if launched.view_dir is not None:
        pulls = count_pulls(transcript, launched.view_dir)
    else:
        pulls = 0 if plan.is_unit_id(pair) else None
    return (round(float(cost), 4) if cost is not None else None,
            int(duration) if duration is not None else None, pulls, transcript)


# --- the walk ------------------------------------------------------------------


def is_order_draft(plan_path: str) -> bool:
    """True when `plan_path` is an order draft (no stages, an order stated), not a plan."""
    try:
        return not plan.load_order_draft(plan_path)[1]
    except (plan.PlanError, ValueError, OSError):
        return False


def draft_walk() -> dict:
    """The walk of an order draft: `unit:base` alone, with nothing to wait on. Local, as
    the engine's `plan-review-walk` enumerates a plan's units and a draft has none."""
    unit = plan.unit_id(plan.PAIR_BASE_NODE)
    return {"levels": [[{"pair": unit, "kind": "unit", "status": "missing",
                         "ready": True, "waiting": []}]]}


def resolve_parallel(requested: "int | None", batch_width: int) -> int:
    """Workers for one level: an explicit request wins, else the level's batch width
    capped by config.md `review-parallel-max` (missing or unparsable -> sequential)."""
    if requested is not None:
        return requested
    try:
        cap = Thresholds(parse_config_md()).review_parallel_max()
    except (KeyError, ValueError, OSError):
        return 1
    return max(1, min(batch_width, cap))


class Driver:
    def __init__(self, args, plan_path: str, env: dict, own: bool = False):
        self.args = args
        self.plan_path = plan_path
        self.env = env
        self.engine_script = AGENTCTL_OWN if own else AGENTCTL_CLI
        self.sid = None if own else args.session
        self.workdir: "str | None" = None
        if own:
            self.workdir_session = os.environ.get(OWN_SESSION_ENV, "").strip() or None
        else:
            self.workdir_session = args.session
        self.view_root = getattr(args, "view_root", None)
        self.named = set(args.pairs.split(",")) if args.pairs else None
        self.spawned: set[str] = set()
        self.results: list[PairResult] = []
        self.refused = False
        self.level_revise = False
        self.level_refused = False
        self.history_dir: "str | None" = None
        self.history_lock = threading.Lock()
        self.draft = is_order_draft(plan_path)
        self.agreed: "str | None" = None
        self.condition_session = self.sid or os.environ.get(OWN_SESSION_ENV, "").strip() or None
        self.checked_sha: str | None = None
        self.expected_sha = getattr(args, "expect_sha256", None)
        self.retry_revise = getattr(args, "retry_revise", False)
        self.review_prior: dict | None = None

    def condition_decisions(self) -> list:
        """The decisions on binding conditions the reviewers' prompts print the conditions with:
        the session's own, the same list the spawner reads for `--condition-session`."""
        return cli_common.condition_decisions_in_store(self.condition_session)

    def engine(self, argv: list[str]) -> dict:
        return run_agentctl(argv, self.env, self.engine_script)

    def read_agreement(self) -> "str | None":
        """The digest of the order understanding the user agreed, from the engine's
        `status` (null unless the agreement gate is active); None when it cannot be read, and
        for an order draft, which has no agreement to be judged against."""
        if self.draft:
            return None
        directive = self.engine(["status", *session_args(self.sid)])
        agreement = ((directive.get("data") or {}).get("order_agreement")) or {}
        return agreement.get("understanding_sha256") if directive.get("ok") else None

    def agentctl(self, verb: str, *extra: str) -> dict:
        return self.engine([verb, *session_args(self.sid), "--target", self.plan_path, *extra])

    def history_file(self, row: dict) -> "str | None":
        """Path of a JSON file holding the pair's recorded reviews, or None for a first review."""
        if row["status"] == "missing":
            return None
        directive = self.agentctl("plan-review-pair-history", "--pair", row["pair"])
        data = directive.get("data") or {}
        if not directive.get("ok"):
            detail = " ".join(str(directive.get("detail", "")).split())
            emit(f"TOPO-HISTORY-UNAVAILABLE: pair={row['pair']} {detail}")
            return None
        if not data.get("records"):
            return None
        with self.history_lock:
            if self.history_dir is None:
                self.history_dir = tempfile.mkdtemp(prefix="topo-history-")
        path = Path(self.history_dir) / f"{row['pair'].replace(':', '-')}.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)

    def cleanup_history(self) -> None:
        if self.history_dir is not None:
            shutil.rmtree(self.history_dir, ignore_errors=True)
            self.history_dir = None

    def read_walk(self) -> dict:
        if self.draft:
            return draft_walk()
        mode = self.env.get("AGENTCTL_PLAN_PREFLIGHT", "on")
        flags = ["--preflight"] if mode != "0" and self.checked_sha is None else []
        expected = self.checked_sha or self.expected_sha
        if expected:
            flags.extend(["--expect-sha256", expected])
        directive = self.agentctl("plan-review-walk", "--format", "json", *flags)
        report = (directive.get("data") or {}).get("preflight")
        if report:
            self.checked_sha = report["plan_sha256"]
            self.review_prior = report.get("review_prior")
            if self.review_prior and self.args.model and self.args.model != self.review_prior.get("model_hint"):
                self.review_prior = {}  # explicit override has no prior
            for problem in report["blockers"]:
                emit(f"PLAN-PREFLIGHT: {problem}")
            for warning in report["warnings"][:5]:
                emit(f"PLAN-PREFLIGHT advice: {warning}")
            if report["pending"] or len(report["warnings"]) > 5:
                emit(f"PLAN-PREFLIGHT: {len(report['pending'])} pending, {len(report['warnings'])} "
                     "advisories. See plan-review-walk --preflight for details.")
            for obs in report["submit_observations"]:
                if obs.get("negative") and obs["negative"] != "discriminates":
                    emit(f"PLAN-PREFLIGHT stage {obs['stage']} negative_control at submission: "
                         f"{obs['negative']} (exit {obs['negative_exit']})")
            if report["blockers"] and mode == "report" and directive.get("action") == "fix_plan":
                return directive["data"]
        if not directive.get("ok"):
            raise RuntimeError(f"plan-review-walk failed: {directive.get('detail', '')}")
        return directive["data"]

    def refuse(self, pair: str, reason: str) -> None:
        self.refused = True
        self.level_refused = True
        emit(f"TOPO-REFUSED: pair={pair} {' '.join(reason.split())}")

    def size_refusal(self, pair: str, history_path: "str | None") -> "str | None":
        """Why the prompt of `pair` must not be spawned: a node it shows over the plan size
        limit, or the full prompt over the spawn ceiling. None when it may, or when the plan
        does not load (the spawner then answers for itself)."""
        try:
            doc = plan.load_order_draft(self.plan_path)[0] if self.draft else plan.load_plan(self.plan_path)
            nodes = (plan.parse_unit(doc, pair),) if plan.is_unit_id(pair) else plan.parse_pair(doc, pair)
            text = reviewer_prompt(self.plan_path, pair,
                                   view_root=self.view_root or config_root.topo_units_root(),
                                   history_path=history_path,
                                   agreed_understanding=self.agreed,
                                   condition_session=self.condition_session)
        except (plan.PlanError, ValueError, OSError):
            return None
        return topo_unit_refusal(doc, ("meta", *nodes), text, model=self.args.model)

    def launch(self, row: dict) -> "Launched | None":
        pair = row["pair"]
        self.spawned.add(pair)
        history_path = self.history_file(row)
        refusal = self.size_refusal(pair, history_path)
        if refusal is not None:
            self.refuse(pair, refusal)
            return None
        sha = hashlib.sha256(Path(self.plan_path).read_bytes()).hexdigest()
        expected = self.checked_sha or self.expected_sha
        if expected is not None and sha != expected:
            self.refuse(pair, "plan changed since preflight. Restart the walk on the edited version.")
            return None
        if history_path is not None:
            view_dir = view_dir_for(self.plan_path, pair, self.view_root, self.condition_decisions(),
                                    history_path=history_path)
        else:
            view_dir = None if plan.is_unit_id(pair) else view_dir_for(
                self.plan_path, pair, self.view_root, self.condition_decisions())
        offset = cost_log_size()
        argv = build_spawn_argv(self.args, pair, self.plan_path, dry_run=False,
                                history_path=history_path, view_root=self.view_root,
                                agreed_understanding=self.agreed,
                                condition_session=self.condition_session, workdir=self.workdir)
        rc, out, err = spawn_pair(argv)
        return Launched(rc, out, err, offset, sha, view_dir)

    def settle(self, pair: str, launched: Launched) -> None:
        try:
            parsed = read_spawn_result(launched.rc, launched.stdout, launched.stderr)
            if parsed.digest != launched.plan_sha:
                raise TopoRefused(
                    f"digest mismatch: reviewer read {parsed.digest}, driver computed {launched.plan_sha}"
                )
            cost, duration, pulls, transcript = pair_telemetry(launched, pair)
        except TopoRefused as exc:
            self.refuse(pair, str(exc))
            return
        extra = [] if self.draft else field_place_concerns(self.plan_path, pair)
        verdict = "revise" if extra else parsed.verdict
        self.results.append(PairResult(pair, verdict, parsed.digest, cost, duration, pulls, transcript))
        emit(
            f"TOPO-PAIR: pair={pair} verdict={verdict} digest={parsed.digest} "
            f"cost_usd={'NA' if cost is None else f'{cost:.4f}'} "
            f"duration_ms={'NA' if duration is None else duration} "
            f"pulls={'NA' if pulls is None else pulls} transcript={transcript or 'NA'}"
        )
        recorded = self.engine(
            record_argv(self.sid, self.plan_path, pair, verdict, parsed.digest,
                        [*parsed.concerns, *extra], parsed.questions, draft=self.draft,
                        transcript=transcript)
        )
        if not recorded.get("ok"):
            self.refuse(pair, f"engine refused the record: {recorded.get('detail', '')}")
        elif verdict == "revise":
            self.level_revise = True

    def needs_review(self, row: dict) -> bool:
        # The engine returns "revise" only while the blocking verdict still
        # binds to this unit or pair. A changed input is reported as stale:*.
        if row["status"] in SATISFIED:
            emit(f"TOPO-CURRENT: pair={row['pair']}")
            return False
        if row["status"] == "revise" and not self.retry_revise:
            emit(f"TOPO-BLOCKED: pair={row['pair']} existing revise. "
                 "Resolve the findings or use --retry-revise for a fresh assessment.")
            self.level_revise = True
            return False
        return True

    def run_level(self, rows: list[dict]) -> None:
        units: list[dict] = []
        pairs: list[dict] = []
        for row in rows:
            pair = row["pair"]
            if self.named is not None and pair not in self.named:
                continue
            if pair in self.spawned:
                continue
            if not self.needs_review(row):
                continue
            if row.get("kind") == "unit":
                units.append(row)
            else:
                pairs.append(row)
        units = self.ready_rows(units)
        self.run_batch(units)
        if units and pairs:
            self.refresh_readiness(pairs)
            pairs = [row for row in pairs if self.needs_review(row)]
        self.run_batch(self.ready_rows(pairs))

    def ready_rows(self, rows: list[dict]) -> list[dict]:
        """The rows to spawn now: every selected row by default, only the ready ones under
        --early-stop (a row named with --pairs is reviewed either way)."""
        batch = []
        for row in rows:
            if not self.args.early_stop or row["ready"] or self.named is not None:
                batch.append(row)
            else:
                emit(f"TOPO-WAITING: pair={row['pair']} waiting={','.join(row['waiting'])}")
        return batch

    def run_batch(self, batch: list[dict]) -> None:
        width = resolve_parallel(self.args.parallel, len(batch))
        if batch and self.review_prior is not None and self.env.get("AGENTCTL_EFFORT_FORECAST") != "0":
            from agentctl.forecast import review_batch
            price = review_batch(self.review_prior, self.results, len(batch), width)
            emit(f"TOPO-FORECAST: jobs={price['jobs']} parallel={price['parallel']} "
                 f"estimated_units={price['usd'] if price['usd'] is not None else 'unknown'} "
                 f"estimated_minutes={price['minutes'] if price['minutes'] is not None else 'unknown'}")
        if width <= 1:
            for row in batch:
                outcome = self.launch(row)
                if outcome is not None:
                    self.settle(row["pair"], outcome)
            return
        with ThreadPoolExecutor(max_workers=width) as pool:
            launched = list(pool.map(self.launch, batch))
        for row, outcome in zip(batch, launched):
            if outcome is not None:
                self.settle(row["pair"], outcome)

    def refresh_readiness(self, rows: list[dict]) -> None:
        """Re-read the walk after a level's units settled, so a pair is not left
        waiting on a unit that was reviewed a moment ago."""
        fresh = {row["pair"]: row for level in self.read_walk()["levels"] for row in level}
        for row in rows:
            current = fresh.get(row["pair"])
            if current is not None:
                row.update(ready=current["ready"], waiting=current["waiting"], status=current["status"])

    def dry_run(self, walk: dict) -> None:
        for depth, rows in enumerate(walk["levels"]):
            emit(f"level {depth}:")
            for row in rows:
                pair = row["pair"]
                if self.named is not None and pair not in self.named:
                    continue
                if not self.needs_review(row):
                    if row["status"] != "revise":
                        continue
                    # Keep the existing read-only history and size preview.
                    emit("  Preview below applies only with --retry-revise.")
                history_path = self.history_file(row)
                refusal = self.size_refusal(pair, history_path)
                if refusal is not None:
                    emit(f"TOPO-REFUSED: pair={pair} {' '.join(refusal.split())}")
                    continue
                spawn_cmd = build_spawn_argv(self.args, pair, self.plan_path, dry_run=False,
                                             history_path=HISTORY_PLACEHOLDER if history_path else None,
                                             view_root=self.view_root,
                                             agreed_understanding=self.agreed,
                                             condition_session=self.condition_session, workdir=self.workdir)
                if history_path:
                    emit(f"  history: {shlex.join([sys.executable, str(self.engine_script), 'plan-review-pair-history', *session_args(self.sid), '--target', self.plan_path, '--pair', pair])}"
                         f" > {HISTORY_PLACEHOLDER}")
                emit("  spawn: " + shlex.join([sys.executable, str(SPAWNER), *spawn_cmd]))
                emit("  record: " + shlex.join(
                    [sys.executable, str(self.engine_script),
                     *record_argv(self.sid, self.plan_path, pair, "<pass|revise>", "<sha256>", [],
                                  draft=self.draft, transcript="<transcript>")]))
                rc, out, err = spawn_pair(build_spawn_argv(self.args, pair, self.plan_path, dry_run=True,
                                                           history_path=history_path,
                                                           view_root=self.view_root,
                                                           agreed_understanding=self.agreed,
                                                           condition_session=self.condition_session,
                                                           workdir=self.workdir))
                chars, files = DRY_CHARS_RE.search(out), DRY_VIEW_RE.search(out)
                if rc != 0 or chars is None or files is None:
                    emit(f"TOPO-REFUSED: pair={pair} spawner --dry-run exited {rc} ({CEILING_HINT})")
                    continue
                emit(f"TOPO-DRY: pair={pair} prompt_chars={chars.group(1)} view_files={files.group(1)}")

    def compose_draft(self) -> str:
        """A draft's review is the one `unit:base` verdict: it stands as recorded, so there
        is nothing for the engine to compose."""
        unit = plan.unit_id(plan.PAIR_BASE_NODE)
        passed = any(r.pair == unit and r.verdict == "pass" for r in self.results)
        emit("COMPOSE: pass" if passed else f"COMPOSE: blocked {unit}")
        return "pass" if passed else "blocked"

    def compose(self) -> str:
        if self.draft:
            return self.compose_draft()
        expected = self.checked_sha or self.expected_sha
        flags = ["--expect-sha256", expected] if expected else []
        directive = self.agentctl("plan-review-compose", *flags)
        if directive.get("ok"):
            emit("COMPOSE: pass")
            return "pass"
        failing = (directive.get("data") or {}).get("failing")
        emit("COMPOSE: blocked " + (",".join(failing) if failing else " ".join(str(directive.get("detail", "")).split())))
        return "blocked"

    def summary(self) -> None:
        known_cost = [r.cost_usd for r in self.results if r.cost_usd is not None]
        known_duration = [r.duration_ms for r in self.results if r.duration_ms is not None]
        pulled = [r for r in self.results if r.pulls is not None and r.pulls >= 1]
        emit(
            f"TOPO-SUMMARY: pairs={len(self.results)} cost_usd={sum(known_cost):.4f} "
            f"duration_ms={sum(known_duration)} pairs_pulled={len(pulled)} "
            f"cost_unknown={sum(r.cost_usd is None for r in self.results)} "
            f"pulls_unknown={sum(r.pulls is None for r in self.results)}"
        )

    def run(self, parser: argparse.ArgumentParser) -> int:
        try:
            return self._run(parser)
        finally:
            self.cleanup_history()

    def _run(self, parser: argparse.ArgumentParser) -> int:
        if self.expected_sha is not None:
            if hashlib.sha256(Path(self.plan_path).read_bytes()).hexdigest() != self.expected_sha:
                print("error: plan changed since review selection. Inspect the new delta.", file=sys.stderr)
                return 2
        self.workdir, refusal = reviewer_workdir(self.workdir_session, os.getcwd())
        if refusal is not None and not self.args.dry_run:
            print(f"error: {refusal}", file=sys.stderr)
            return 2
        if not self.draft:
            problems = plan_submission_problems(self.plan_path, self.workdir_session)
            if problems:
                print(f"error: {SUBMISSION_REFUSAL}", file=sys.stderr)
                for problem in problems:
                    print(f"  {problem}", file=sys.stderr)
                return 2
        self.agreed = self.read_agreement()
        try:
            walk = self.read_walk()
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        known = {row["pair"] for level in walk["levels"] for row in level}
        if self.named is not None and not self.named <= known:
            parser.error(f"--pairs names unknown pair(s): {', '.join(sorted(self.named - known))}")
        if self.args.dry_run:
            self.dry_run(walk)
            return 0
        in_scope = [row for level in walk["levels"] for row in level
                    if self.named is None or row["pair"] in self.named]
        all_current = all(row["status"] in SATISFIED for row in in_scope)
        stopped_by_refusal = False
        try:
            for depth in range(len(walk["levels"])):
                if depth:
                    walk = self.read_walk()
                self.level_revise = self.level_refused = False
                self.run_level(walk["levels"][depth] if depth < len(walk["levels"]) else [])
                if (self.level_revise or self.level_refused) and self.args.early_stop:
                    stopped_by_refusal = self.level_refused
                    break
            composed = self.finish(stopped_by_refusal)
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        self.summary()
        return self.exit_code(composed, all_current)

    def finish(self, stopped_by_refusal: bool) -> str:
        if stopped_by_refusal:
            return "none"
        if self.named is not None:
            walk = self.read_walk()
            open_pairs = [row["pair"] for level in walk["levels"] for row in level
                          if row["status"] not in SATISFIED]
            if open_pairs:
                emit("COMPOSE: skipped scoped run; not current: " + ",".join(open_pairs))
                named_open = [p for p in open_pairs if p in self.named]
                return "skipped-blocked" if named_open else "skipped"
        return self.compose()

    def exit_code(self, composed: str, all_current: bool) -> int:
        if self.refused:
            return 2
        if composed == "blocked" or composed == "skipped-blocked":
            return 1
        if not self.spawned and all_current:
            return 3
        return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--session", default=None,
                   help="engine session id owning the plan review (required without --own; "
                        f"with --own optional, and must name the session {OWN_SESSION_ENV} names)")
    p.add_argument("--own", action="store_true",
                   help=f"own mode for a linked child: the session is {OWN_SESSION_ENV} (which "
                        "must be set) and every engine call goes through agentctl-own.py")
    p.add_argument("--plan", required=True, help="plan file to review (the walk target)")
    selector = p.add_mutually_exclusive_group()
    selector.add_argument("--complexity", choices=("low", "medium", "high"), default=None,
                          help="reviewer model tier (default high)")
    selector.add_argument("--model", default=None, help="explicit reviewer model alias")
    p.add_argument("--dry-run", action="store_true",
                   help="list per-level commands and each pair's prompt size; spawn nothing")
    stop = p.add_mutually_exclusive_group()
    stop.add_argument("--early-stop", action="store_true",
                      help="stop after a level containing a revise or a refusal (default: review all missing and stale pairs)")
    stop.add_argument("--no-early-stop", action="store_true",
                   help="accepted no-op alias for the default walk")
    p.add_argument("--parallel", type=int, default=None,
                   help="concurrent spawns within one level (default: the level's batch width, "
                        "capped by review-parallel-max; 1 is sequential)")
    p.add_argument("--pairs", default=None, help="comma list of pair ids to review, in walk order")
    p.add_argument("--expect-sha256", help="bind this run to the plan-review-delta --brief digest")
    p.add_argument("--retry-revise", action="store_true",
                   help="request a fresh verdict even on unchanged, blocking revise records")
    p.add_argument("--view-root", default=None,
                   help="directory the per-pair view directories are built under "
                        "(default: the topo-units root)")
    p.add_argument("--ledger", default=None,
                   help="condition-4 gap ledger path (sets AGENTCTL_ESCALATION_LEDGER); "
                        "refused with --own")
    return p


def check_mode(parser: argparse.ArgumentParser, args) -> None:
    """Exit 2 unless the flags and `AGENTCTL_OWN_SESSION` agree on one mode."""
    if not args.own:
        if OWN_SESSION_ENV in os.environ:
            parser.error(f"{OWN_SESSION_ENV} is set: a linked child reviews only with --own")
        if args.session is None:
            parser.error("--session is required without --own")
        return
    own_session = os.environ.get(OWN_SESSION_ENV, "").strip()
    if not own_session:
        parser.error(f"--own needs {OWN_SESSION_ENV} set to the contour's session")
    if args.session is not None and args.session != own_session:
        parser.error(f"--session {args.session} is not the session {OWN_SESSION_ENV} names; "
                     "under a linked child's contour the review runs on that session only")
    if args.ledger:
        parser.error("--ledger is not available with --own")


def main(argv: "list[str] | None" = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.parallel is not None and args.parallel < 1:
        parser.error("--parallel must be at least 1")
    check_mode(parser, args)
    plan_path = Path(args.plan).resolve()
    if not plan_path.is_file():
        parser.error(f"--plan {args.plan}: no such file")
    env = dict(os.environ)
    if args.ledger:
        ledger = Path(args.ledger).resolve()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.touch()
        env["AGENTCTL_ESCALATION_LEDGER"] = str(ledger)
    return Driver(args, str(plan_path), env, args.own).run(parser)


if __name__ == "__main__":
    sys.exit(main())
