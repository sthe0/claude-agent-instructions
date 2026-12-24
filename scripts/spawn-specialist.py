#!/usr/bin/env python3
"""Wrap `claude -p` spawn of a specialization skill.

Replaces the hand-assembled shell template in CLAUDE.md § Spawning specialists.
The wrapper handles the *process* concerns around spawning so the manager only
has to provide the cognitive inputs (kind, plan, done criterion, etc.):

  1. Validate args; refuse to spawn an unknown specialization.
  2. Read config.md constants (max-recursion-depth, budget-*-usd).
  3. Enforce the hard recursion cap before spawning.
  4. Resolve the budget tier to a concrete --max-budget-usd value.
  5. Auto-embed the permissions digest into the prompt.
  6. Assemble the prompt exactly per CLAUDE.md template.
  7. Spawn `claude -p --output-format json`.
  8. Forward the specialist's text result to stdout; validate that some line
     carries one of the known return markers (else wrap in MALFORMED:).
  9. Append a JSONL row to ~/.local/log/claude-spawn-costs.jsonl with the
     run's kind / budget / depth / cost / duration / marker.

Use --dry-run to print the assembled prompt and command without spawning.
"""
from __future__ import annotations

import argparse
from contextvars import ContextVar
import atexit
import datetime as dt
import fnmatch
import glob
import hashlib
import json
import math
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Mapping, NamedTuple, Sequence

import proc_tree  # sibling module in scripts/; supervised launch + recursive teardown
from agentctl import grants  # the sole validator every materialized rule/add_dir passes through
from agentctl import brief_order  # the size line a brief is judged against and its five order parts
from agentctl import classify  # the recorded class of a session read as a size
from agentctl import config as agentctl_config  # the kill-switch resolver is reached as an attribute so a test can swap it
from agentctl.cost import COST_LOG
from agentctl.config import (  # the one definition of the child-contour kill switch
    CHILD_CONTOUR_LINKING_ENV,
    CHILD_CONTOUR_LINKING_KEY,
    Thresholds,
    child_noanswer_recovery_enabled,
    resource_grant_hook_enabled,
    resource_grant_hook_timeout_s,
)
from agentctl.dispatch import parse_marker  # the one function the parent routes a spawn's stdout with
from agentctl import norm_handoff  # the one definition of the handoff record the child engine adopts
from agentctl.own_contour import OWN_CONTOUR_VERBS, OWN_SESSION_ENV, own_plan_path  # the channel's env name, verb set and plan path
from agentctl.plan import (  # parse the TOML plan for a single-stage brief projection
    PlanError,
    is_unit_id,
    load_order_draft,
    load_plan,
    load_plan_with_digest,
    parse_pair,
    parse_unit,
    executor_side_digest,
    stage_closure_digest,
    understanding_digest,
)
from agentctl import plan_store  # an older plan version's referenced files, by hash
from agentctl.stage_norm import StageNorm
from agentctl.cli_common import _archive_difficulty  # files an open difficulty record the way every other exit from the cycle does
from agentctl.state import PARENT_DIFFICULTY_ENV, GateRecord, Node, format_parent_difficulty
from agentctl.render import (  # build_site_prompt is the one place a spawn's plan content is built
    SitePrompt,
    TopoUnitsCorrupt,
    build_site_prompt,
    non_plan_brief_text,
)
from lib import hook_wiring  # the managed-settings path, one definition
from lib import argv_text  # one place decides how an argv value names its text
from lib import planning_only
from lib import marker_extract  # unconditional second-pass marker extraction (model is the primary classifier)
from lib import engine_session_binding, host_stamp  # host stamp of a cost row
from lib import fix_firings  # firing log of flagged fixes (child-noanswer-recovery writes fix A rows)
from agentctl import tool_contracts  # the one parser of an interpreter call's script operand
from lib import shell_tokens
from lib import project_root
from lib import opencode_cost  # tokens, cost and models of an OpenCode session, unknown when its store does not give them
from lib.declared_home import declared_home_admission, declared_refusal  # a user-declared acceptance home
from lib import host_llm, opencode_spawn  # the host a session is bound to; the OpenCode host's preflight, permission mapping, argv and event stream
from lib.runtime_models import HOST_CLAUDE, HOST_OPENCODE
from agentctl import exempt_paths
try:
    from lib.telemetry import live  # the spawn event; fail-open, a no-op under AGENTCTL_TELEMETRY=off
except Exception:  # telemetry must never stop a spawn
    live = None
from lib import spawn_prompt_files as _prompt_files  # the files a composed system prompt is made of, shared with the engine's ceiling check
from lib.config_root import agent_home, harness_config_root, iter_transcripts, plans_dir, projects_roots, skills_dir, topo_units_root  # config-root resolver (isolated system root)
from lib.kind_baselines import (  # re-exported below so `MOD.KIND_BASELINES` etc. keep working for importlib callers
    ACCEPT_EDITS_TRUSTED_KINDS as _ACCEPT_EDITS_TRUSTED_KINDS,
    KIND_BASELINES,
    PLANNER_CHECK_ORDER_COVERAGE_RULE,
    PLANNER_LIST_DENIED_RULE,
    PLANNER_PLAN_GRANTS_RULE,
    SCRIPTS_DIR,
    baseline_for_workdir,
)
from lib.spawn_ceiling import (  # re-exported: tests and callers read these off this module
    AUTOCOMPACT_CEILING_TOKENS,
    CLIENT_TRIGGER_FLOOR_MARGIN_TOKENS,
    MODEL_FLOOR_WINDOW_TOKENS,
    OUTPUT_RESERVE_TOKENS,
    PRECOMPUTE_BUFFER_FRACTION,
    PROMPT_CHARS_PER_TOKEN,
    SPAWN_AUTOCOMPACT_WINDOW_TOKENS,
    dispatch_prompt_ceiling_chars,
    dispatch_prompt_ceiling_tokens,
)
from lib.planner_plan_check import (  # single shared home for return-marker + plan checks
    MARKER_RE,
    PLAN_PATH_RE,
    RETURN_MARKERS,
    check_planner_return,
    extract_marker,
    markers_for_kind,
    validate_marker,
    validate_planner_plan,
)
from session_scope import registry  # scope registry: deregister the child's scope on exit

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = skills_dir()
CONFIG_MD = REPO_ROOT / "config.md"
PERMISSIONS_CLI = REPO_ROOT / "scripts" / "permissions-cli.py"


def _spawn_tags() -> dict:
    """Best-effort session/ticket tags for the cost log (enables per-ticket attribution).

    ticket: $CLAUDE_TICKET, else a TICKET-123 pattern in cwd (dedicated mounts encode it).
    session_id: $CLAUDE_CODE_SESSION_ID if the harness exposes it, else None.
    """
    ticket = os.environ.get("CLAUDE_TICKET")
    if not ticket:
        m = re.search(r"[A-Z][A-Z0-9]+-\d+", os.getcwd())
        ticket = m.group(0) if m else None
    return {"session_id": os.environ.get("CLAUDE_CODE_SESSION_ID"), "ticket": ticket}


def _spawner_session_field(session: str | None) -> dict:
    """The engine session this spawn was made on behalf of: --session, else the spawner's own
    contour, else the engine session the harness conversation last drove."""
    spawner = session or os.environ.get(OWN_SESSION_ENV) or host_stamp.task_key()
    if not spawner:
        return {}
    task_id = host_stamp.current_task_id(spawner)
    return {"spawner_session": spawner, **({"task_id": task_id} if task_id else {})}


ROOT_SESSION_ENV = "AGENTCTL_ROOT_SESSION_ID"
# Stamp-only: AGENTCTL_RUNTIME_HOST also arms the cross-host refusal in spawn-cursor-escape.py
# and in this wrapper, so it must not be set in a Claude child that never had it.
ROOT_HOST_ENV = "AGENTCTL_ROOT_HOST"


def _root_context(environ: "Mapping[str, str]") -> dict:
    """The host, harness version and root session of the task a spawner works for: inherited
    from the environment a parent spawn set, else read from the spawner being the root itself
    (Claude Code when it carries CLAUDE_CODE_SESSION_ID; an OpenCode root sets the variables)."""
    context = {
        ROOT_HOST_ENV: environ.get(ROOT_HOST_ENV) or environ.get("AGENTCTL_RUNTIME_HOST")
        or ("claude" if environ.get("CLAUDE_CODE_SESSION_ID") else None),
        host_stamp.HARNESS_VERSION_ENV: host_stamp.bind_time_version(environ),
        ROOT_SESSION_ENV: environ.get(ROOT_SESSION_ENV) or engine_session_binding.harness_session_id(environ),
    }
    return {name: value for name, value in context.items() if value}


def _performing_models(payload) -> "list[str]":
    """The full model ids the child ran on, in the order the result reports them (the same
    vocabulary as the quality rows, not the CLI alias the spawn asked for)."""
    usage = payload.get("modelUsage") if isinstance(payload, dict) else None
    return [m for m in usage if isinstance(m, str)] if isinstance(usage, dict) else []


def _spawn_host_stamp(payload, environ: "Mapping[str, str]") -> dict:
    """The host stamp of a spawn-cost row: the host, harness version and root session of the
    task the spawn belongs to (a nested spawn carries its task's root, not its parent's own
    session) and the model ids the child performed on. An unknown host stays null."""
    context = _root_context(environ)
    return host_stamp.stamp(
        context.get(ROOT_HOST_ENV),
        context.get(host_stamp.HARNESS_VERSION_ENV),
        _performing_models(payload),
        context.get(ROOT_SESSION_ENV),
    )


CONFIG_KEY_RE = re.compile(r"^\|\s*`([a-z0-9-]+)`\s*\|\s*`([^`]+)`\s*\|")


def parse_config_md() -> dict[str, str]:
    """Extract `key` -> `value` from the markdown table in config.md."""
    constants: dict[str, str] = {}
    for line in CONFIG_MD.read_text(encoding="utf-8").splitlines():
        m = CONFIG_KEY_RE.match(line)
        if m:
            constants[m.group(1)] = m.group(2)
    return constants


def budget_value(tier: str, constants: dict[str, str]) -> str:
    key = f"budget-{tier}-usd"
    if key not in constants:
        raise SystemExit(f"error: {key} not defined in config.md")
    return constants[key]


# Multiple of a spawn's tier LABEL above which realized cost triggers one stderr
# soft-warn line (no kill, no non-zero exit) — a cheap calibration signal.
SOFT_WARN_MULT = 2.0

# Seconds the wrapper waits for the child to exit once the child's final result line is read,
# before it reaps the child's process group and returns that result. Overridable through
# FINAL_RESULT_GRACE_ENV, read once per wrapper run.
FINAL_RESULT_GRACE_S = 30.0
FINAL_RESULT_GRACE_ENV = "SPAWN_FINAL_RESULT_GRACE_S"
# Time the readers get to drain a pipe after the child exited or was reaped.
_PIPE_DRAIN_S = 2.0


def runaway_ceiling(constants: dict[str, str]) -> str:
    """The single global runaway backstop passed as --max-budget-usd to every
    spawn (spawn-runaway-ceiling-usd in config.md). Under flat billing the
    per-tier budget-*-usd values are expected-size LABELS, not kill-caps; the
    kill is this one high ceiling. Fail-safe: if the key is absent, fall back to
    the large tier so a partial rollout can never remove the backstop entirely
    (never unbounded)."""
    key = "spawn-runaway-ceiling-usd"
    if key in constants:
        return constants[key]
    return budget_value("large", constants)


def recursion_max(constants: dict[str, str]) -> int:
    key = "max-recursion-depth"
    if key not in constants:
        raise SystemExit(f"error: {key} not defined in config.md")
    return int(constants[key])


def build_child_lineage(inherited: "str | None", own_id: "str | None") -> str:
    """Child's AGENT_LINEAGE_IDS: the inherited lineage (this spawn's own
    ancestors) plus the spawning session's own id, ordered and deduped, so a
    parent and its synchronously-spawned descendants form one write-lineage
    (see session_scope.detector.detect_conflicts)."""
    ids = registry.parse_lineage(inherited)
    if own_id and own_id not in ids:
        ids.append(own_id)
    return registry.format_lineage(ids)


def build_child_env(
    environ: "Mapping[str, str]", depth_next: int, session_id: "str | None", host: str = "claude",
) -> dict:
    """The environment a spawned child starts with: the parent's, plus the spawn markers,
    minus TMUX_PANE. A child runs headless and owns no pane, yet a hook that finds the
    variable acts for that pane: ccgram's SessionStart binds the window to the child
    whenever the spawner was detached from the parent `claude`, which hides the nesting
    from ccgram's own process-ancestry check. Also minus the harness session ids a parent's
    shell carries (`opencode_spawn.dropped_env(host)`), which name the parent, never the child,
    and, for a Claude-host child, an OpenCode marker inherited from an OpenCode parent."""
    dropped = {"TMUX_PANE", *opencode_spawn.dropped_env(host)}
    inherited = {name: value for name, value in environ.items() if name not in dropped}
    if host != HOST_OPENCODE and inherited.get("AGENTCTL_RUNTIME_HOST") == HOST_OPENCODE:
        del inherited["AGENTCTL_RUNTIME_HOST"]
    return {
        **inherited,
        **_root_context(environ),
        "AGENT_RECURSION_DEPTH": str(depth_next),
        "CLAUDE_CODE_DISABLE_CRON": "1",
        "AGENT_LINEAGE_IDS": build_child_lineage(environ.get("AGENT_LINEAGE_IDS", ""), session_id),
    }


def permissions_digest(project_file: Path | None) -> str:
    """Run permissions-cli.py digest for global + optional project file. Empty string if no grants."""
    chunks: list[str] = []
    cmd = [sys.executable, str(PERMISSIONS_CLI), "digest"]
    out = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if out.stdout.strip():
        chunks.append(out.stdout.rstrip())
    if project_file is not None:
        out = subprocess.run(
            cmd + ["--file", str(project_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        if out.stdout.strip():
            chunks.append(out.stdout.rstrip())
    return "\n\n".join(chunks)


def brief_eligible(args: argparse.Namespace) -> bool:
    """Whether the spawn is scoped to one stage (`--stage-index` and `--plan` both
    given). The plan is never inlined either way: `plan_site` builds the stage brief
    or, without a stage, the plan summary, and the rest is read from the view
    directory the prompt names."""
    return getattr(args, "stage_index", None) is not None and bool(getattr(args, "plan", None))


def plan_site_kind(args: argparse.Namespace) -> str:
    """Which `render.SITE_KINDS` site the spawn's plan section is, by argv alone."""
    review_topo = getattr(args, "review_topo", None)
    if review_topo is not None:
        return "topo-unit" if is_unit_id(review_topo) else "topo-pair"
    if brief_eligible(args):
        return "dispatch-stage-brief"
    if getattr(args, "kind", None) == "thinker":
        return "whole-plan-review"
    return "dispatch-no-stage"


def load_review_doc(path: str) -> tuple:
    """`(doc, sha256)` of a `--review-topo` target: a plan, or an order draft — a file with
    no `[[stage]]` entries that states an order, which only `unit:base` can be reviewed
    from. A file that has stages but does not load as a plan is refused as before."""
    try:
        doc, _data, sha256 = load_plan_with_digest(path)
        return doc, sha256
    except PlanError:
        try:
            doc, staged = load_order_draft(path)
        except PlanError:
            doc, staged = None, True
        if staged:
            raise
        return doc, hashlib.sha256(Path(path).read_bytes()).hexdigest()


def site_condition_decisions(args: argparse.Namespace, *, inherited_ids: Sequence[str] = ()) -> list:
    """The decisions on binding conditions the spawn's session reads, so the plan content a
    reviewer sees shows each condition as it now stands (`render.build_site_prompt`). Nothing for
    a spawn with no engine session (the plan file as written). A session named by
    `--condition-session` must read (the reviewer is promised the current text); the spawn's own
    session may be unreadable. In that case, show the plan as written unless the handoff needs
    current text for inherited_ids: an unreadable history cannot establish that the original
    text still applies."""
    from agentctl.cli_common import condition_decisions_in_store

    named = getattr(args, "condition_session", None)
    state_root = getattr(args, "state_root", None)
    if named:
        try:
            return condition_decisions_in_store(named, state_root)
        except Exception as exc:  # noqa: BLE001 - any unreadable state is named, not a traceback
            raise ValueError(
                f"the session named by --condition-session ({named!r}) does not read "
                f"({type(exc).__name__}); name a session whose state reads, or drop "
                "--condition-session to show the conditions as the plan file writes them"
            ) from exc
    try:
        return condition_decisions_in_store(
            getattr(args, "session", None) or os.environ.get(OWN_SESSION_ENV), state_root)
    except Exception as exc:  # noqa: BLE001 - report unreadable session state without a traceback
        if inherited_ids:
            conditions = ", ".join(repr(cid) for cid in inherited_ids)
            raise ValueError(f"inherited binding condition {conditions} has no current text that can "
                             f"be verified: restore access to the setter decision history before dispatch "
                             f"({type(exc).__name__})") from exc
        print(f"spawn-specialist: the session's state does not read ({type(exc).__name__}); "
              "binding conditions are shown as the plan file writes them", file=sys.stderr)
        return []


def plan_site(
    args: argparse.Namespace, *, view_root: "Path | str | None" = None,
    history: "dict | None" = None, materialize: bool = True,
) -> SitePrompt:
    """The plan content this spawn's prompt passes, through `render.build_site_prompt`. A
    `--plan` that does not load as a typed plan is a plain brief, passed as its own text
    (`render.non_plan_brief_text`). Raises ValueError for a stage, pair or unit the plan
    does not have, or a brief past the inline limit."""
    if not argv_text.is_readable_file(args.plan):
        raise SystemExit(argv_text.file_arg_error("--plan", args.plan))
    kind = plan_site_kind(args)
    selector: dict = {}
    if kind == "dispatch-stage-brief":
        selector["stage"] = args.stage_index
    elif kind in ("topo-pair", "topo-unit"):
        selector["unit" if kind == "topo-unit" else "pair"] = args.review_topo
        selector["agreed_understanding"] = getattr(args, "agreed_understanding", None)
    try:
        return build_site_prompt(
            kind, args.plan, view_root=view_root, history=history,
            materialize=materialize, condition_decisions=site_condition_decisions(args), **selector,
        )
    except PlanError:
        if kind in ("topo-pair", "topo-unit"):
            raise
        return SitePrompt(non_plan_brief_text(args.plan), (), frozenset())


def _load_session_state(args: argparse.Namespace, session_id: "str | None"):
    from agentctl.store import FileStateStore

    if not session_id:
        return None
    root = getattr(args, "state_root", None)
    try:
        return (FileStateStore(root) if root is not None else FileStateStore()).load(session_id)
    except Exception:  # noqa: BLE001 - an unreadable state is no state: the spawn launches either way
        return None


def _spawn_session_state(args: argparse.Namespace):
    """The state of the session the spawn belongs to (`--session`, else its own contour's), or
    None when there is none or it does not read: the spawn launches either way."""
    return _load_session_state(args, getattr(args, "session", None) or os.environ.get(OWN_SESSION_ENV))


def _named_session_state(args: argparse.Namespace):
    """The state of the session `--session` names, or None when none is named or it does not
    read. Unlike `_spawn_session_state` it never falls back to the spawn's own contour: only a
    session the orderer names makes a spawn handed planning."""
    return _load_session_state(args, getattr(args, "session", None))


def handed_planning_lines(args: argparse.Namespace, state) -> list[str]:
    """The brief section of a spawn handing planning for the agreed order of `state`: planning's
    own order with the whole agreed order as material, read from the draft files the agreement
    and the last executor-side revision name and checked against the digests recorded there.
    Raises ValueError, naming who acts next, when the agreed order does not read, is not complete
    or has drifted from what was agreed."""
    from agentctl.cli_order import beside_records

    agreement = state.order_agreement
    revised = next((r for r in reversed(state.executor_side_revisions)
                    if r.get("agreed_understanding_sha256") == agreement.understanding_sha256), None)
    drafts = {"agreed": agreement.draft_path}
    if revised and revised.get("plan"):
        drafts["revised"] = revised["plan"]
    docs: dict = {}
    problems: list[str] = []
    for label, path in drafts.items():
        try:
            docs[label], _staged = load_order_draft(path)
        except (OSError, PlanError) as exc:
            problems.append(f"the {label} draft {path!r} does not read ({type(exc).__name__}: {exc})")
    for label, doc in docs.items():
        if understanding_digest(doc) != agreement.understanding_sha256:
            problems.append(f"the {label} draft {drafts[label]!r} no longer carries the customer side "
                            f"the user agreed (its understanding digest differs from the agreement's)")
    shown = "revised" if revised and revised.get("plan") else "agreed"
    recorded = revised["executor_side_sha256"] if shown == "revised" else agreement.executor_side_sha256
    if shown in docs and executor_side_digest(docs[shown]) != recorded:
        problems.append(f"the {shown} draft {drafts[shown]!r} has an executor side that no "
                        f"order-executor-revise recorded (its digest differs from the recorded one)")
    problems += brief_order.handed_order_problems(docs.values())
    if problems:
        raise ValueError(brief_order.planning_refusal_text(problems, args.session))
    executor_doc = docs[shown]
    return brief_order.planning_order_lines(
        docs["agreed"].meta.order, executor_doc.meta.order, agreement,
        site_condition_decisions(args), beside_records(executor_doc))


def order_part_section(
    args: argparse.Namespace, site: "SitePrompt | None", brief_texts: Sequence[str],
) -> list[str]:
    """The size line of this spawn and, above it, the check that its brief carries the five
    order parts (`brief_order`). Raises ValueError naming the missing parts and the way on; returns
    the brief section a spawn executing a new-form stage carries (the order as the stage states
    it), else nothing. A spawn that executes no stage and declares no size is small: today's
    prompt, with no read of the thresholds or of any session. A spawn naming `--session` with a
    size declaration, no `--stage-index` and a session with an agreed new-form order hands
    planning: planning's own order with the agreed order as material (an old-form agreed order
    keeps today's prompt, and a session that does not read leaves the spawn to its explicit
    inputs). Refuse if required size thresholds cannot be read, an above-threshold handoff lacks
    the text of a known inherited condition, or the agreed order handed as material is incomplete."""
    declared = getattr(args, "declared_size", None)
    flags = getattr(args, "size_flags", None) or ()
    doc = None
    if brief_eligible(args):
        try:
            doc = load_plan(args.plan, strict=False)
        except (PlanError, OSError):
            doc = None
    stage = None
    if doc is not None:
        stage = next((s for s in doc.stages if s.index == args.stage_index), None)
        if stage is not None and stage.spawn_kind() != getattr(args, "kind", None):
            stage = None
    if stage is not None and stage.place is None:
        return []
    if stage is None and not brief_order.explicit_declared(declared, flags):
        return []
    session_state = None
    if (stage is None and getattr(args, "stage_index", None) is None
            and brief_order.session_case_declared(declared, flags)):
        session_state = _named_session_state(args)
        if session_state is not None and session_state.order_agreement is None:
            session_state = None
    if session_state is not None and not session_state.order_agreement.customer_side_agreed:
        return []
    try:
        verdict = brief_order.resolve_size(
            stage=stage, declared_size=declared, size_flags=flags, thr=Thresholds(),
            session_above=None if session_state is None
            else classify.recorded_above(getattr(session_state, "weight_class", None)))
    except (OSError, KeyError, ValueError) as exc:
        raise ValueError(f"cannot classify this spawn: restore the size thresholds in config.md "
                         f"before dispatch ({exc})") from exc
    if not verdict.above:
        return []
    if session_state is not None:
        return handed_planning_lines(args, session_state)

    texts = list(brief_texts)
    if stage is None and site is not None and getattr(args, "plan", None):
        try:
            load_plan(args.plan, strict=False)
        except PlanError:
            texts.append(site.text)
        except OSError:
            pass
    headed = {}
    for text in texts:
        headed.update(brief_order.headed_sections(text))
    new_form = stage is not None and stage.place is not None
    condition_lines: list[str] = []
    if new_form:
        how_kept = doc.meta.sub_plan.how_kept if doc.meta.sub_plan is not None else []
        inherited = None
        if how_kept:
            from agentctl.cli_common import inherited_binding_conditions

            state = _spawn_session_state(args)
            inherited = inherited_binding_conditions(state) if state is not None else None
        decisions = site_condition_decisions(args, inherited_ids=tuple(held.condition for held in how_kept))
        condition_lines = brief_order.binding_condition_lines(stage, how_kept, decisions, inherited)
    parts = brief_order.order_parts(headed, stage=stage, condition_lines=condition_lines)
    violations = brief_order.order_part_violations(parts)
    if violations:
        raise ValueError(brief_order.refusal_text(
            violations, verdict, stage_index=getattr(args, "stage_index", None)))
    return brief_order.order_section_lines(parts) if new_form else []


def own_contour_brief_lines(args: argparse.Namespace, own_plan: "Path | None" = None,
                            *, started: bool = False) -> list[str]:
    """The brief section of a linked child, in place of `## The engine belongs to the
    parent`: its own engine contour, the channel that moves it, the plan file it alone
    may write, the route for a norm that is wrong, and the terminal state. The verbs are
    quoted from the channel's own verb set so the brief cannot name a set the channel
    does not run. `started` is `norm_handoff.child_starts_approved` for this spawn: the
    child's session starts executing the sub-plan the user approved, so it is told to
    execute and not to plan; every verb it is told to run comes from `norm_handoff`."""
    verbs = ", ".join(f"`{v}`" for v in sorted(OWN_CONTOUR_VERBS))
    channel = f"python3 {Path(SCRIPTS_DIR) / 'agentctl-own.py'}"
    review_driver = own_contour_review_command()
    marker_source = (
        "one of the markers your brief names"
        if is_manager_kind(getattr(args, "kind", None))
        else "see § Return markers"
    )
    return [
        "## Your own engine contour",
        "",
        "You are a linked child: your own `agentctl` session (`AGENTCTL_OWN_SESSION`) "
        "holds the parent stage's norm as its handoff, and your production edits are "
        "released only while that session is at EXECUTING, VERIFYING or RESOLUTION. The "
        "parent's session and plan stay the parent's; you move your own only through "
        f"the channel `{channel} <verb> ...`, which places `--session` itself (never "
        f"pass one) and runs only: {verbs}. `approve` takes `--by agent` only, and "
        "`partition` takes no `--m*`/`--unit` flag — the delivery-partition decision "
        "stays the root's. Every other verb (`resolve`, `resolve-permission`, "
        "`present-plan`, `reset`, ...) is the parent's: return a marker "
        f"({marker_source}) instead of calling it.",
        "",
        *(
            [
                "You start executing. The user approved the sub-plan for your stage, and the "
                "reconstruction of your order was confirmed before you were spawned, so you "
                "write, submit and review no plan. Your session is already at EXECUTING with "
                f"that stage as its one stage: `{norm_handoff.START_VERB}`, do the work, "
                f"`{norm_handoff.RESULT_VERBS[0]} --status passed` and "
                f"`{norm_handoff.RESULT_VERBS[1]}`. Return `COMPLETED:` only once your "
                "session is at RESOLUTION (`status` shows it); from any earlier node the "
                "stage is not closed. `classify`, `plan`, `submit-plan` and `approve` refuse "
                "on this session, each naming the verb to run instead.",
                "",
                "If a stage fails, run `" + "`, `".join(norm_handoff.DEPARTURE_VERBS[:3])
                + "` and then `" + norm_handoff.DEPARTURE_VERBS[3] + "` with no `--plan`: "
                "the session approves that replan itself while the course stays inside your "
                "order. A `replan --plan` is judged against the order you were handed: one "
                "inside it is refused (use the plan-less `replan`); one outside it (another "
                "or no `parent_norm`, the parent's check dropped, a resource your handoff does "
                f"not grant) is refused and routed to the parent: record the mismatch with "
                f"{norm_handoff.PARENT_NORM_CRITIQUE} (the refusal names the verbs your node accepts: "
                "`critique` only runs in the difficulty cycle, which opens on a failed stage result), then "
                f"return `{norm_handoff.LEAVE_ORDER_MARKER}` naming the reason; the parent's dispatch "
                "verifies that record, and a marker without it reaches the parent as a plain replan "
                "proposal. A `replan --plan` ignores `--breaks-condition` (the refusal says so); the "
                "plan-less `replan --breaks-condition <id>` is the one that raises it, and it is refused until the level that "
                "set the condition decides the objection; do not decide it yourself, and do not wait "
                f"for it: return `{norm_handoff.LEAVE_ORDER_MARKER}` naming the condition and the "
                "objection id the refusal gives; once it is decided the same replan, run again in this session, passes. The replan "
                "ceiling is routed to the parent the same way as a departure from the order "
                f"({norm_handoff.PARENT_NORM_CRITIQUE}, then `{norm_handoff.LEAVE_ORDER_MARKER}`).",
                "",
            ]
            if started
            else [
                "Path to EXECUTING: `classify`, `plan`, write a plan of your own that "
                "declares the parent stage's norm digest as `[meta.order] parent_norm` and "
                "carries its `verify_command` verbatim in its final checks, `submit-plan`, "
                "`plan-review` (an independent thinker's review), `approve --by agent`, "
                "`partition` (no flags), `next-stage`.",
                "",
                "Small-change path: when your change is within the small-change bound, "
                "`classify --changed-lines <n>` settles it without a plan — then "
                "`next-stage`, edit, `record-result --status passed` and `verify-final`. "
                "Return `COMPLETED:` only once your session is at RESOLUTION (`status` "
                "shows it); from any earlier node the stage is not closed.",
                "",
                *(
                    [
                        f"Your plan file is `{own_plan}`: yours alone, writable while you "
                        "plan and frozen once you execute (to change it then, `replan`); "
                        f"submit it with `{channel} submit-plan --plan {own_plan}`.",
                        "",
                    ]
                    if own_plan is not None
                    else []
                ),
                f"To have your plan reviewed, run `{review_driver} --plan <plan>`: it walks "
                "the plan, spawns one read-only thinker per unit and per pair, records each "
                "verdict and composes the pass on your own session. Pass no `--session` — "
                "it comes from your contour (`AGENTCTL_OWN_SESSION`) — and no `--ledger`. A "
                "`revise` verdict blocks `approve --by agent`: amend the plan, `submit-plan` "
                "it again and re-run the command.",
                "",
            ]
        ),
        "If the norm itself is wrong — it cannot be met as stated — run `declare`, "
        "`investigate`, then `critique --failure-address normative --norm-target "
        "parent` (and the four cause flags `critique` requires) through the channel, and "
        "return `REPLAN:`; do not rewrite the "
        "parent's norm or plan.",
        "",
        "Terminal state: when your stage's own check is green, run `verify-final` on "
        "your own session through the channel, then return `COMPLETED:`. `resolve` and "
        "the parent's `record-result` are the parent's.",
        "",
    ]


def push_checkpoint_text(push_rules: "Sequence[str]") -> str:
    """The checkpoint brief's push sentence, built from the same rules the child's
    `--settings` carries (`push_allow_rules`), so the brief cannot name a push the child
    may not run."""
    if not push_rules:
        return "Commit only: no push rule was granted for this stage. Never land. "
    commands = ", ".join(f"`{rule[len('Bash('):-1]}`" for rule in push_rules)
    return (
        f"Push your own branch after each commit with exactly {commands}: the allow rule "
        "matches only that spelling, so any other form (no operand, `HEAD:<ref>`, a flag) "
        "stops on a permission prompt. Never push another branch and never land. "
        "The rule was granted because the git config at launch could not remap this push "
        "(`push.default=upstream`, `remote.<r>.push`, `push.followTags`, "
        "`push.recurseSubmodules` were checked); do not change git config. Residual: it "
        "does not pin the URL (`remote.<r>.pushurl`, `url.<base>.insteadOf`, "
        "`url.<base>.pushInsteadOf`) or the code "
        "the push runs (a `pre-push` hook, `core.hooksPath`, `core.sshCommand`), and "
        "config changed after launch is not re-checked. "
    )


def assemble_prompt(
    args: argparse.Namespace,
    depth: int,
    permissions: str,
    *,
    workdir: "str | None" = None,
    permission_mode: "str | None" = None,
    add_dir_paths: "list[str] | None" = None,
    stage_grant_entries: "list[dict] | None" = None,
    evidence_dir: "str | None" = None,
    topo_bundle: "str | None" = None,
    site: "SitePrompt | None" = None,
    own_contour: bool = False,
    own_plan: "Path | None" = None,
    push_rules: "Sequence[str]" = (),
    started: bool = False,
) -> str:
    constraints = (argv_text.read_arg_text(args.constraints) or "").rstrip()
    done_criterion = argv_text.read_arg_text(args.done_criterion)
    dossier = (
        argv_text.read_required_file(args.context_dossier, "--context-dossier")
        if args.context_dossier
        else ""
    )

    sections = [f"AGENT_RECURSION_DEPTH={depth}", ""]
    continue_worktree = getattr(args, "continue_worktree", None)
    if continue_worktree:
        sections += [
            "## Continue the prior stage — do NOT fork fresh",
            "",
            f"This stage depends on a prior stage whose committed-but-un-landed work "
            f"lives in the linked worktree `{continue_worktree}` (build on its branch). "
            f"`cd` into that worktree and continue on its branch, creating the worktree "
            f"only if it is absent — never `git worktree add` a fresh branch off "
            f"origin/main for this stage, or you will fork away from and lose the prior "
            f"stage's work.",
            "",
        ]
    if topo_bundle is not None:
        plan_label = (
            "## Working plan — topological review unit or pair "
            "(projected; the full plan is never inlined for --review-topo — "
            "see § File-access scope for the per-pair view directory)"
        )
        plan_body = topo_bundle
    else:
        if site is None:
            site = plan_site(args, view_root=getattr(args, "view_root", None))
        if brief_eligible(args):
            plan_label = (
                f"## Working plan — stage {args.stage_index} brief "
                "(projected; a field too long to print here is read from the view directory "
                "named below)"
            )
        else:
            plan_label = (
                "## Working plan — summary (stage products only; the plan is never inlined, "
                "read from the view directory named below)"
            )
        plan_body = site.text
    sections += [plan_label, "", plan_body, ""]
    sections += order_part_section(args, site, [constraints, done_criterion or "", dossier])
    sections += [
        "## Done criterion for this step",
        "",
        f"{done_criterion}  *({args.criterion_type})*",
        "",
    ]
    if getattr(args, "planning_only", False):
        sections += planning_only.brief_lines()
    if constraints:
        sections += ["## Constraints", "", constraints, ""]
    if dossier:
        sections += [
            "## Context dossier (what you may not infer from CLAUDE.md / repo / memory)",
            "",
            dossier,
            "",
        ]
    if permissions:
        sections += [
            "## Permissions previously granted (apply during your work)",
            "",
            permissions,
            "",
        ]
    if workdir is not None or permission_mode is not None or add_dir_paths or stage_grant_entries:
        scope_lines = ["## File-access scope", ""]
        if workdir is not None:
            scope_lines.append(f"- Working directory: `{workdir}`")
        if permission_mode is not None:
            scope_lines.append(f"- Permission mode: `{permission_mode}`")
        if add_dir_paths:
            for path in add_dir_paths:
                scope_lines.append(f"- Additional directory: `{path}`")
        if stage_grant_entries:
            scope_lines.append("- Stage grants (provenance):")
            scope_lines.extend(stage_grant_provenance_lines(stage_grant_entries))
        scope_lines.append("")
        sections += scope_lines
    if own_contour:
        sections += own_contour_brief_lines(args, own_plan, started=started)
    else:
        sections += [
            "## The engine belongs to the parent",
            "",
            "The `agentctl` session and plan driving this task are the parent's, not "
            "yours — never call a user-authority verb (AGENTCTL_USER_AUTHORITY_VERBS in "
            "scripts/lib/widening_targets.py: approve, resolve-permission, resolve, "
            "dispatch, record-result, replan, and the rest of that set). The read-only "
            "verbs this brief prescribes, and `classify`/`status` on your own "
            "session, are allowed. Keep cwd at your working directory root and run "
            "repo-relative commands without `cd`-ing first: `python3 "
            "<abs-path>/agentctl-cli.py <verb> ...` works from any cwd; the "
            "repo-relative `python3 scripts/agentctl-cli.py <verb> ...` only when your "
            "cwd already is the repo/worktree root. If your work needs a parent-engine "
            "action, return a marker "
            + (
                "(one of the markers your brief names)"
                if is_manager_kind(getattr(args, "kind", None))
                else "(see § Return markers)"
            )
            + " instead of calling it yourself.",
            "",
        ]
    if getattr(args, "kind", None) == "planner":
        sections += [
            "## Prescribed research commands",
            "",
            "Before drafting, run these against the ENGINE'S own state rather than "
            "assuming a stage's grants will materialize as you expect, or that a "
            "past denial means what its transcript text alone suggests:",
            "",
            f"- `python3 {SCRIPTS_DIR}/agentctl-cli.py plan-grants --plan <plan-path> "
            "--format compact` — what each stage's declared/derived grants will "
            "actually materialize to in a spawned child's --settings.",
            f"- `python3 {SCRIPTS_DIR}/check-spawn-tool-run.py --list-denied "
            "--transcript <transcript-path>` — every tool call a past transcript was "
            "actually refused, so a stage's grants can be sized against real denials.",
            "",
        ]
    if getattr(args, "kind", None) == "developer":
        sections += [
            "## Verification command hygiene",
            "",
            "Run verification commands (tests, linters) as a single BARE command — "
            "no `&&`, `;`, or pipes (classified as multiple operations), no `$VAR` "
            "shell expansion (classified as simple_expansion), and no `python3 -c` "
            "(requires approval). Reference paths as absolute arguments inside your "
            "working directory rather than `cd`-ing first.",
            "",
        ]
        sections += [
            "## Checkpoints",
            "",
            "Commit each checkpoint as soon as its own control goes green — don't "
            "batch unrelated checkpoints into one commit. "
            + push_checkpoint_text(push_rules)
            + "Keep evidence (test output, command logs, intermediate artifacts) in the "
            "durable evidence directory below, not under `/tmp` or another OS-temp "
            "scratch root — a scratch root can be swept before anyone reviews it.",
            "",
            (
                f"Evidence directory for this stage: `{evidence_dir}`"
                if evidence_dir
                else "Evidence directory: none provided for this spawn (no --session/"
                "--stage-index) — keep evidence under your working directory instead."
            ),
            "",
        ]
    sections.append("If your work needs an action not covered, return PERMISSION-REQUEST: with the request.")
    if not is_manager_kind(getattr(args, "kind", None)):
        sections.append(
            "If you hit a small specific question whose answer is needed to continue, return CLARIFY: (see § Return markers)."
        )
    return "\n".join(sections)


# The empty specialization: a depth n+1 manager with no role SKILL.md and no
# appended marker protocol. Used by the overcome-difficulty escape.
MANAGER_KIND = "manager"


def is_manager_kind(kind: str | None) -> bool:
    return kind == MANAGER_KIND


def skill_path(kind: str) -> Path:
    """Resolve a specialization's SKILL.md. Global (~/.claude/skills/<kind>/) wins;
    project-local (<cwd>/.claude/skills/specializations/<kind>/) is the documented
    fallback (CLAUDE.md dispatch table) so a project ships domain experts spawnable
    with the same claude -p isolation, without polluting the global catalog. Returns
    the global path when neither exists, so the caller's not-found error names it."""
    return _prompt_files.skill_path(kind, SKILLS_DIR)


def composed_system_prompt_file(skill: Path) -> Path:
    """SKILL.md with the shared marker-protocol appended, as a temp file.

    Specialization SKILL.md files reference skills/specializations/_shared/
    marker-protocol.md instead of each repeating the invocation contract and
    the CLARIFY:/PERMISSION-REQUEST: format blocks. A spawned specialist gets
    its SKILL.md as the system prompt and has no guarantee of reading linked
    files, so the spawn is the composition point that must inline the shared
    text (invariant: no information loss at spawn time). Falls back to the
    bare SKILL.md when no shared file exists (project-local skills that carry
    their own contract).
    """
    shared = _prompt_files.shared_protocol_path(skill)
    if shared is None:
        return skill
    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", prefix="skill-composed-", delete=False, encoding="utf-8"
    )
    with tmp:
        tmp.write(composed_system_prompt_text(skill))
    return Path(tmp.name)


def composed_system_prompt_text(skill: Path) -> str:
    """The text `composed_system_prompt_file` puts in its file: SKILL.md and, when one exists, the shared protocol."""
    shared = _prompt_files.shared_protocol_path(skill)
    text = skill.read_text(encoding="utf-8")
    return text if shared is None else text + "\n\n---\n\n" + shared.read_text(encoding="utf-8")


_INSPECTING = ContextVar("inspecting_handoff", default=False)


def log_cost_entry(entry: dict) -> None:
    if _INSPECTING.get():
        if entry.get("event") == "refused" and re.fullmatch(r"[a-z0-9-]+", entry.get("reason", "")):
            print(f"handoff-refusal: {entry['reason']}", file=sys.stderr)
        return
    COST_LOG.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with COST_LOG.open("a+b") as f:
        size = f.seek(0, 2)
        if size:
            f.seek(size - 1)
            if f.read(1) != b"\n":
                line = "\n" + line  # a row an interrupted write cut short must not swallow this one
        f.write(line.encode("utf-8"))


def plan_file_digest(path) -> "str | None":
    """sha256 of the plan file's bytes: the digest the engine's plan history records for a plan
    version (`load_plan_with_digest`, `cli_common._plan_file_sha256`). Read from the bytes, so
    it never raises a `PlanError` (a markdown plan loads as no plan) and a spawn never fails on
    it; None when the file cannot be read."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def spawn_cost_entry(
    args: argparse.Namespace, *, ts: str, cap, depth: int, cost_usd, duration_ms, marker,
    marker_source, exit_code: int, malformed: bool, extraction, outcome_class, child_session_id,
    transcript_path, topo_pair, topo_plan_sha256, resume=None, resume_marker=None,
    child_project_override=None, resume_spent_usd=None, session_total_usd=None, spawner_stamp=None,
    extractor_host=HOST_CLAUDE, host_fields=None,
) -> dict:
    """The row a finished spawn appends to the cost log. `plan_review` is set for a thinker
    spawned with `--plan-review` or `--review-topo`: a spawn that reviews the plan `--plan` names,
    with that file's digest. `review_pair` stays what `--review-topo` names, so a whole-plan or
    stage-scoped review adds no pair row for the pair-cost consumers. `spawner_stamp` is the
    spawner identity read before the launch (absent, it is read here); `host_fields` is what the
    child's host adds."""
    reviews_plan = bool(getattr(args, "plan_review", False)) or topo_pair is not None
    plan_sha256 = topo_plan_sha256 if topo_plan_sha256 is not None else (
        plan_file_digest(args.plan) if reviews_plan else None)
    return {
        "ts": ts,
        "event": "spawn",
        "kind": args.kind,
        "budget_tier": args.budget,
        "budget_usd_cap": cap,
        "effort": args.effort,
        "depth": depth,
        "cost_usd": cost_usd,
        "session_total_usd": session_total_usd,
        "duration_ms": duration_ms,
        "return_marker": marker,
        "return_marker_source": marker_source,
        "exit_code": exit_code,
        "malformed": malformed,
        "stage_index": args.stage_index,
        "plan_path": str(args.plan),
        "extractor_invoked": extraction is not None,
        "extractor_model": marker_extract.model(extractor_host) if extraction is not None else None,
        "extractor_degraded": extraction.degraded if extraction is not None else None,
        "extraction_reason": extraction.reason if extraction is not None else None,
        "outcome_class": outcome_class,
        "child_session_id": child_session_id,
        "transcript_path": str(transcript_path) if transcript_path is not None else None,
        "review_pair": topo_pair,
        "plan_sha256": plan_sha256,
        **({"plan_review": True} if reviews_plan else {}),
        **({"resume": {
            "cost_usd": resume_spent_usd if resume.cost_usd is not None else None,
            "duration_ms": resume.duration_ms,
            "exit_code": resume.returncode, "marker": resume_marker,
        }} if resume is not None else {}),
        **(spawner_stamp if spawner_stamp is not None else _spawner_session_field(args.session)),
        **_spawn_tags(),
        **(host_fields or {}),
        **({"child_outside_project_override": child_project_override} if child_project_override else {}),
    }


def session_total_already_logged(child_session_id: "str | None", cost_log: "Path | None" = None) -> float:
    """The running total the cost log already holds for one child session, 0.0 when none.

    A resumed `claude -p` reports the running total of its whole session, not what the one
    run spent, so a dispatch's own spend is that total minus this figure. A row written
    before the log carried `session_total_usd` holds the reported total in `cost_usd`
    (or, when the dispatch resumed for a marker, in `resume.cost_usd`).
    """
    if not child_session_id:
        return 0.0
    path = cost_log or COST_LOG
    total, explicit = 0.0, None
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                if child_session_id not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("child_session_id") != child_session_id:
                    continue
                if isinstance(row.get("session_total_usd"), (int, float)):
                    explicit = float(row["session_total_usd"])
                    continue
                resume = row.get("resume") if isinstance(row.get("resume"), dict) else {}
                for value in (row.get("cost_usd"), resume.get("cost_usd")):
                    if isinstance(value, (int, float)):
                        total = max(total, float(value))
    except OSError:
        return 0.0
    return explicit if explicit is not None else total


EXIT_NORM_LOOP = 3
# 4 is also "claude not on PATH"; the engine tells the two apart by the
# `Refusal: grant-widening` line on stdout.
EXIT_GRANT_WIDENING = 4


def log_refused(reason: str, extra: dict) -> None:
    """Log a spawn that was refused before reaching `claude -p` (recursion cap, unknown kind, etc.).
    Visible in cost-report.py as a separate category."""
    entry = {
        "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "event": "refused",
        "reason": reason,
        **extra,
    }
    log_cost_entry(entry)


def opencode_permission_plan(settings: dict, permission_mode, workdir: str, add_dir_paths: "list[str]"):
    """The OpenCode permission plan of a child's `--settings` payload; `unmapped` names every rule with no
    OpenCode form, which the spawn refuses (a rule dropped silently would leave the child under a grant
    set other than the stage's)."""
    permissions = settings.get("permissions") or {}
    return opencode_spawn.permission_config(
        permission_mode, workdir, add_dir_paths,
        permissions.get("allow") or [], permissions.get("deny") or [],
        opencode_spawn.credential_deny_paths(),
    )


def refuse_unmapped(args: argparse.Namespace, plan, environ: "Mapping[str, str]") -> bool:
    """True after refusing a plan that holds a rule with no OpenCode form: the message and the `refused` row
    are written here, so the two places that build a plan refuse the same way."""
    if not plan.unmapped:
        return False
    refusal = opencode_spawn.Refusal("unmapped-grant", "; ".join(plan.unmapped))
    print(f"error: refusing to spawn under OpenCode ({refusal.code}): no OpenCode form for {refusal.detail}; "
          "no Claude child is started in its place", file=sys.stderr)
    log_opencode_refusal(args, refusal, environ)
    return True


def log_opencode_refusal(args: argparse.Namespace, refusal, environ: "Mapping[str, str]") -> None:
    """The spawn-cost row of a spawn refused under OpenCode: the stamp and spawner session of a spawn row,
    no models and no cost (no child ran), outcome `refused`, the structured reason."""
    log_cost_entry({
        "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "event": "refused",
        "reason": refusal.reason(),
        "kind": args.kind,
        "plan_path": str(args.plan) if getattr(args, "plan", None) else None,
        "code": refusal.code,
        "detail": refusal.detail,
        "outcome": "refused",
        "denying": True,
        "cost_usd": opencode_cost.UNKNOWN_COST,
        **_spawner_session_field(args.session),
        **_spawn_host_stamp(None, environ),
        "models": None,
    })


CHILD_OUTSIDE_PROJECT = "child-outside-project"
GIT_PROBE_TIMEOUT_S = 10
PROJECT_SETTINGS_DIR = ".claude"  # a project's own settings directory, not the harness config root
_GIT_ENV_DROPPED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
PARENT_SOURCE_PROJECT_DIR = "CLAUDE_PROJECT_DIR"
PARENT_SOURCE_TRANSCRIPT = "transcript"
PARENT_SOURCE_CWD = "cwd"
PARENT_SOURCE_UNRESOLVED = "unresolved"


class ParentProject(NamedTuple):
    """Where the parent session runs and whether that place registers hooks."""
    root: "str | None"
    source: str
    session: "str | None"
    files: tuple
    hooks: bool


def _git_checkout_root(directory: str) -> "tuple[str | None, str]":
    """(root, note): the root `.claude/settings.local.json` is read from for a start
    directory inside a git checkout - the main checkout's root for a linked worktree.
    root is None outside git; note is 'unknown' when git could not answer in time."""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROPPED}
    try:
        proc = subprocess.run(
            ["git", "-C", directory, "rev-parse", "--path-format=absolute",
             "--git-dir", "--git-common-dir", "--show-toplevel"],
            capture_output=True, text=True, timeout=GIT_PROBE_TIMEOUT_S, env=env,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None, "unknown"
    lines = proc.stdout.splitlines()
    if proc.returncode != 0 or len(lines) < 3 or not lines[2]:
        return None, ""
    git_dir, common_dir, toplevel = lines[0], lines[1], lines[2]
    linked = os.path.realpath(git_dir) != os.path.realpath(common_dir)
    if linked and os.path.basename(common_dir) == ".git":
        return os.path.dirname(common_dir), ""
    return toplevel, ""


def _user_level_settings() -> "set[str]":
    root = harness_config_root()
    return {
        os.path.realpath(p)
        for p in (root / "settings.json", root / "settings.local.json", hook_wiring.managed_settings_path())
    }


def project_settings_sources(directory: str) -> "tuple[tuple[str, ...], str]":
    """(files, note): the project settings files Claude Code loads for a session started
    in `directory` - `.claude/settings.json` there, `.claude/settings.local.json` at the
    git root (the main checkout's for a linked worktree; the directory itself outside
    git or when that root is $HOME) and the legacy `.claude/settings.local.json` there.
    The harness root's user-level files and the managed file never count. note is
    'unknown' when git timed out: the local file at the git root is then not accounted
    for."""
    start = os.path.realpath(directory)
    root, note = _git_checkout_root(start)
    local_root = start if root is None or os.path.realpath(root) == os.path.realpath(Path.home()) else os.path.realpath(root)
    candidates = [
        os.path.join(start, PROJECT_SETTINGS_DIR, "settings.json"),
        os.path.join(local_root, PROJECT_SETTINGS_DIR, "settings.local.json"),
        os.path.join(start, PROJECT_SETTINGS_DIR, "settings.local.json"),
    ]
    user_level = _user_level_settings()
    files = [
        c for c in dict.fromkeys(candidates)
        if os.path.isfile(c) and os.path.realpath(c) not in user_level
    ]
    return tuple(files), note


SETTING_SOURCES_USER_ONLY = "user"
SETTING_SOURCES_WITH_PROJECT = "user,project,local"


def dispatched_venue(
    workdir: str, session_id: "str | None", state_root: "Path | None" = None,
) -> "tuple[str | None, str | None]":
    """`(venue_settings, None)` when `workdir` is the delivery venue `agentctl dispatch`
    starts a child of `session_id` in; `(None, reason)` otherwise. `venue_settings` is
    that venue's `.claude/settings.local.json` when the file exists
    (`agentctl.dispatch.venue_project_settings`, the function dispatch forwards it
    with), else None.

    The venue counts only when all hold: the session state comes from the default
    engine store, whose writes the permission-surface guard's G1-state branch gates
    (a `--state-root` store is unguarded, so its venue can be forged); `workdir` is
    that venue by realpath; the venue is a repository checkout
    (`lib/project_root.make_probe` answers True) outside every scratch root; and its
    project settings documents still hash to what `agentctl approve` recorded
    (`agentctl.dispatch.changed_venue_settings`), so a document planted there after
    approval by a write the guard never saw is not loaded."""
    if not session_id:
        return None, "no --session names the engine session whose delivery venue it would be"
    if state_root is not None:
        return None, "--state-root names an engine store other than the default, guarded one"
    from agentctl.dispatch import changed_venue_settings, venue_project_settings
    from agentctl.store import FileStateStore

    try:
        state = FileStateStore().load(session_id)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        return None, f"the engine state of session {session_id} is unreadable ({exc})"
    if state is None:
        return None, f"there is no engine session {session_id}"
    venue, venue_settings = venue_project_settings(state)
    if venue is None:
        return None, f"session {session_id} records no delivery venue"
    if os.path.realpath(workdir) != os.path.realpath(venue):
        return None, f"the child starts in {workdir}, not in the delivery venue {venue} session {session_id} records"
    if project_root.make_probe(exempt_paths.builtin_scratch_roots())(venue) is not True:
        return None, (
            f"the delivery venue {venue} is no repository checkout (no `.git` directory with "
            f"HEAD, worktree `.git` file whose gitdir holds HEAD, or `.arc` directory)"
        )
    if _under_scratch(venue):
        return None, f"the delivery venue {venue} is under a scratch root"
    changed = changed_venue_settings(state.venue_settings_at_approve, venue)
    if changed:
        return None, f"{', '.join(changed)} changed since `agentctl approve` recorded the venue's settings"
    return venue_settings, None


def _under_scratch(directory: str) -> bool:
    real = os.path.realpath(directory)
    return any(
        os.path.commonpath([real, os.path.realpath(root)]) == os.path.realpath(root)
        for root in exempt_paths.builtin_scratch_roots()
    )


def _login_home() -> str:
    """The home directory the password database names for this user: an env prefix
    (`HOME=…`) does not move it."""
    return pwd.getpwuid(os.getuid()).pw_dir


CONFIG_ROOT_NAMES = (".claude-agent", ".claude")


def _parent_transcripts(session: str, extra_roots: "Sequence[str]" = ()) -> "list[Path]":
    """`session`'s transcripts under the config roots of `_login_home()` and under `extra_roots`
    (an admitted declared home) — never under a root an env variable names, which the caller
    may have set."""
    home = _login_home()
    roots = [Path(home, name) for name in CONFIG_ROOT_NAMES] + [Path(root) for root in extra_roots]
    found: "list[Path]" = []
    for root in roots:
        found.extend(root.joinpath("projects").glob(f"*/{glob.escape(session)}.jsonl"))
    return found


def _declared_home(login_roots: "set[str]", opencode: bool) -> "tuple[str | None, str | None]":
    """`(home, refusal)` of the declared acceptance home the agent home names: `home` when the
    spawn guard admits it, `refusal` when the user declared it but it lacks a guard of the
    login root; both None when the agent home is a login root or is not declared."""
    home = os.path.realpath(agent_home())
    if home in login_roots:
        return None, None
    login = _login_home()
    if declared_home_admission(home, login, CONFIG_ROOT_NAMES, opencode):
        return home, None
    return None, declared_refusal(home, login, CONFIG_ROOT_NAMES, opencode)


def _store_and_home_refusal(login_roots: "set[str]") -> "str | None":
    home = os.path.realpath(agent_home())
    if home not in login_roots:
        return f"the agent home {home} is none of the login home's config roots ({', '.join(sorted(login_roots))})"
    if os.path.realpath(os.environ.get("HOME", "")) != os.path.realpath(_login_home()):
        return f"$HOME {os.environ.get('HOME', '')!r} is not the login home {_login_home()}"
    return None


def config_root_refusal() -> "str | None":
    """Why the spawn must not run, or None. When the parent session's transcript is
    found under a config root of the login home, the env this spawner runs with must
    resolve to that same place: `harness_config_root()` (where the child reads user
    settings) is the root holding the transcript, `agent_home()` (the engine store) is
    one of the login home's config roots, and `$HOME` is the login home. Otherwise an
    env prefix such as `CLAUDE_CONFIG_DIR=/tmp/h` would hand the child user settings,
    and the engine a store, that nothing guards. The root check is unconditional; a
    found transcript adds the check that the harness root is the one holding it."""
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "").strip()
    login_roots = {os.path.realpath(os.path.join(_login_home(), name)) for name in CONFIG_ROOT_NAMES}
    declared, refusal = _declared_home(login_roots, opencode=False)
    if refusal:
        return refusal
    transcripts = _parent_transcripts(session, [declared] if declared else []) if session else []
    holders = {os.path.realpath(t.parent.parent.parent) for t in transcripts}
    login_roots = login_roots | {declared} if declared else login_roots
    harness = os.path.realpath(harness_config_root())
    if harness not in login_roots:
        return f"the child's config root {harness} is none of the login home's config roots ({', '.join(sorted(login_roots))})"
    if holders and harness not in holders:
        return f"the child's config root {harness} is not {', '.join(sorted(holders))}, which holds the parent session's transcript"
    return _store_and_home_refusal(login_roots)


def opencode_config_root_refusal() -> "str | None":
    """`config_root_refusal` for a spawn under OpenCode: the child reads no Claude harness root, so only the
    engine-store and `$HOME` checks apply. The probe harness's own isolated run root is exempt: its agent
    home is a scratch directory by construction."""
    if opencode_spawn.in_harness_root():
        return None
    login_roots = {os.path.realpath(os.path.join(_login_home(), name)) for name in CONFIG_ROOT_NAMES}
    declared, refusal = _declared_home(login_roots, opencode=True)
    if refusal:
        return refusal
    return _store_and_home_refusal(login_roots | {declared} if declared else login_roots)


def starts_in_parent_project(workdir: str, session: "str | None") -> bool:
    """True when `workdir` is, by realpath, the project root the parent session runs in,
    resolved from its transcript under the login home's config roots or an admitted declared
    home (never from `$CLAUDE_PROJECT_DIR`, which an env prefix sets), and that root is
    outside scratch. The parent already loads that place's project settings, so the child
    gains nothing the parent lacks."""
    if not session:
        return False
    login_roots = {os.path.realpath(os.path.join(_login_home(), name)) for name in CONFIG_ROOT_NAMES}
    declared, _ = _declared_home(login_roots, opencode=False)
    root = _transcript_root(session, _parent_transcripts(session, [declared] if declared else []))
    return root is not None and os.path.realpath(workdir) == os.path.realpath(root) and not _under_scratch(root)


def user_only_reason(workdir: str, not_venue: "str | None", session: "str | None") -> "str | None":
    """Why the child loads user settings only, or None when it may load project sources:
    it starts in the approved delivery venue (`not_venue` is None) or in the parent's own
    project root."""
    if not_venue is None or starts_in_parent_project(workdir, session):
        return None
    return not_venue


def project_settings_refusal(
    project_settings: "Path | str", venue_settings: "str | None", not_venue: "str | None",
) -> "str | None":
    """Why `--project-settings` is refused, or None when it is exactly the file
    `agentctl dispatch` forwards: the settings file of a venue `dispatched_venue`
    accepts (`venue_settings`; `not_venue` is its refusal reason).

    Difficulty removed: accepting any `.claude/settings.local.json` the spawner could
    reach let an agent forge one in a scratch directory and have its rules merged into
    the child's --settings grant."""
    if not_venue is not None:
        return not_venue
    if venue_settings is None or os.path.realpath(project_settings) != os.path.realpath(venue_settings):
        return f"it is not the delivery venue's settings file ({venue_settings or 'none'})"
    return None


def registers_hook(files: Sequence[str]) -> bool:
    """True when any of `files` has a non-empty `hooks` object; a file that cannot be
    read or parsed counts as registering (fail closed)."""
    for f in files:
        try:
            data = json.loads(Path(f).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        hooks = data.get("hooks") if isinstance(data, dict) else None
        if isinstance(hooks, dict) and hooks:
            return True
    return False


def _transcript_root(session: str, transcripts: "Sequence[Path] | None" = None) -> "str | None":
    """The start directory of `session`, from its newest transcript's first `cwd`: that cwd
    when the transcript's project directory is named after it, else its nearest ancestor
    that is. None when the transcript is missing, unreadable, carries no cwd or matches none.
    `transcripts` are the candidates; by default every one `iter_transcripts` finds."""
    try:
        found = list(transcripts) if transcripts is not None else iter_transcripts(f"*/{glob.escape(session)}.jsonl")
        newest = max(found, key=lambda p: p.stat().st_mtime) if found else None
        if newest is None:
            return None
        cwd = None
        with newest.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                value = record.get("cwd") if isinstance(record, dict) else None
                if isinstance(value, str) and value:
                    cwd = value
                    break
    except (OSError, UnicodeDecodeError):
        return None
    if cwd is None:
        return None
    for candidate in (Path(cwd), *Path(cwd).parents):
        if _project_dir_name(str(candidate)) == newest.parent.name:
            return str(candidate)
    return None


def parent_project(env: "dict | None" = None) -> ParentProject:
    """The parent session's project root and whether its project settings register a hook.
    Root order: $CLAUDE_PROJECT_DIR, else the session transcript's cwd (the Bash tool
    exports the session id, not the project dir), else the process cwd. A session whose
    root cannot be resolved counts as registering hooks (fail closed)."""
    env = os.environ if env is None else env
    session = env.get("CLAUDE_CODE_SESSION_ID", "").strip() or None
    named = env.get(PARENT_SOURCE_PROJECT_DIR, "").strip()
    if named:
        root, source = named, PARENT_SOURCE_PROJECT_DIR
    elif session:
        root = _transcript_root(session)
        source = PARENT_SOURCE_TRANSCRIPT if root else PARENT_SOURCE_UNRESOLVED
    else:
        root, source = os.getcwd(), PARENT_SOURCE_CWD
    if root is None:
        return ParentProject(None, source, session, (), True)
    files, note = project_settings_sources(root)
    return ParentProject(root, source, session, files, registers_hook(files) or note == "unknown")


def decide_child_project(parent: ParentProject, child_files: Sequence[str]) -> "str | None":
    """None to let the spawn pass, else the reason to refuse it: the child loads no project
    settings while the parent's place registers hooks (or could not be resolved)."""
    if child_files or not parent.hooks:
        return None
    return "parent-unresolved" if parent.root is None else "parent-hooks"


def _child_project_gate(args, workdir: str, user_only: "str | None") -> "tuple[int | None, dict | None]":
    """(exit code, override record): the exit code when the spawn must stop here, the
    override record when --allow-child-outside-project let a refused spawn pass.
    `user_only` is the reason the child loads user settings only; such a child loads
    no project settings wherever it starts."""
    reason = args.allow_child_outside_project
    if reason is not None and not reason.strip():
        print("error: --allow-child-outside-project needs a non-blank REASON", file=sys.stderr)
        log_refused("child-outside-project-blank-override", {"kind": args.kind})
        return 2, None
    parent = parent_project()
    child_files = project_settings_sources(workdir)[0] if user_only is None else ()
    verdict = decide_child_project(parent, child_files)
    if verdict is None:
        return None, None
    child_dir = os.path.realpath(workdir)
    if parent.root is None:
        where = f"the parent session {parent.session} (its start directory could not be resolved from a readable transcript)"
    else:
        where = f"the parent session runs in {parent.root} ({parent.source})"
        if parent.files:
            where += ", whose project settings " + ", ".join(parent.files) + " register hooks"
    if reason is not None:
        print(
            f"notice: --allow-child-outside-project: spawning in {child_dir}, which is in no project, "
            f"while {where}; reason: {reason.strip()}",
            file=sys.stderr,
        )
        return None, {"reason": reason.strip(), "parent_root": parent.root, "child_dir": child_dir}
    print(f"Refusal: {CHILD_OUTSIDE_PROJECT}")
    if user_only is not None:
        workdir_remedy = (
            f"pass --workdir {parent.root} (the project root the parent's transcript names); or "
            if parent.source == "transcript" and os.path.realpath(child_dir) != os.path.realpath(parent.root)
            else ""
        )
        print(
            f"error: the child in {child_dir} would load user settings only (--setting-sources user) because "
            f"{user_only}, while {where}; the child would run without those hooks. Remedy: "
            f"{workdir_remedy}start it in the session's approved delivery venue (`agentctl "
            f"dispatch`, or --session naming that session with --workdir the venue); or, for a "
            f"deliberate exception, --allow-child-outside-project REASON.",
            file=sys.stderr,
        )
    else:
        print(
            f"error: the child would start in {child_dir}, which is in no project (Claude Code loads "
            f"project settings and hooks from the start directory, and .claude/settings.local.json "
            f"from the git root), while {where}; the child would run without those hooks. Remedy: "
            f"pass --workdir inside a project; or create .claude/settings.local.json ({{}} suffices) "
            f"at the git root of {child_dir} (the main checkout's root for a linked worktree); or, "
            f"for a deliberate exception, --allow-child-outside-project REASON.",
            file=sys.stderr,
        )
    log_refused(CHILD_OUTSIDE_PROJECT, {
        "kind": args.kind, "workdir": child_dir, "parent_root": parent.root,
        "parent_source": parent.source, "parent_session": parent.session, "verdict": verdict,
    })
    return 2, None


def positive_budget(value: str) -> float:
    amount = float(value)
    if not math.isfinite(amount) or amount <= 0:
        raise argparse.ArgumentTypeError("expected a finite positive budget")
    return amount


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--kind", required=True, help="specialization name (must exist at ~/.claude/skills/<kind>/SKILL.md); 'manager' is the empty specialization: a vanilla child with no role SKILL.md and no appended marker protocol, returning RESOLVED/INVESTIGATION/LOOP_DETECTED/PERMISSION-REQUEST")
    p.add_argument("--plan", type=Path, required=True, help="path to the markdown plan; mark the step the specialist owns with **<<this step>>**")
    p.add_argument("--done-criterion", required=True,
                   help="concrete done criterion for the step; '@<path>' reads it from a file")
    p.add_argument(
        "--criterion-type",
        choices=("measurable", "acceptance-review"),
        required=True,
        help="how the criterion will be verified",
    )
    p.add_argument("--constraints", default="",
                   help="scope / do-not-touch / deadlines; '@<path>' reads them from a file")
    p.add_argument("--context-dossier", type=Path, help="path to a file with the conversation-context digest")
    p.add_argument("--budget", choices=("small", "medium", "large"), default="medium", help="budget tier from config.md (kind=developer floors small->medium: the static prefix alone ~$1)")
    p.add_argument("--max-budget-usd", type=positive_budget,
                   help="lower this invocation's spend ceiling to the caller's remaining budget")
    p.add_argument("--project-permissions", type=Path, help="project-scope permissions.json to also include in the digest")
    p.add_argument(
        "--project-settings",
        type=Path,
        help="kind=developer only: the .claude/settings.local.json of the delivery venue "
             "--session records in the default engine store, for a child started in that venue "
             "(what `agentctl dispatch` forwards; anything else is refused); its "
             "permissions.allow/deny entries are merged into this child's --settings grant "
             "(distinct from --project-permissions, which only affects the prose digest)",
    )
    p.add_argument(
        "--permission-mode",
        choices=("default", "plan"),
        help="claude --permission-mode for the spawned process. The wider modes "
        "(acceptEdits/auto/bypassPermissions/dontAsk) are no longer user-settable "
        "here -- they are internal decisions resolve_permission_mode makes per "
        "kind (acceptEdits for developer/tech-writer), never a flag value a "
        "caller can widen to. Default: harness default (per-kind via "
        "resolve_permission_mode) when unset.",
    )
    model_group = p.add_mutually_exclusive_group(required=True)
    model_group.add_argument(
        "--complexity",
        choices=("low", "medium", "high"),
        help="task difficulty -> sub-agent model: low=haiku, medium=sonnet, high=opus. "
        "The manager sets this per spawn from how hard the ASSIGNED task is, not the "
        "specialization. Rubric: "
        "low  = mechanical / narrow / fully specified (single-file edit by an example, "
        "rename, format/lint fix, fetch-and-summarize); "
        "medium = standard implementation or analysis (multi-file change with tests, "
        "scoped refactor, standard plan, routine debugging) -- pick this when unsure; "
        "high = subtle reasoning, architecture, tricky debugging, cross-cutting change, "
        "or adversarial verification where correctness is load-bearing. "
        "Required unless --model is given: there is no inherit-the-parent-model "
        "fallback, the manager always classifies. Clamped by --max-complexity if set.",
    )
    model_group.add_argument(
        "--model",
        help="explicit model alias (e.g. sonnet, haiku, opus). An intentional exact "
        "override, NOT subject to --max-complexity (which only clamps the "
        "--complexity classification path). Mutually exclusive with --complexity; "
        "prefer --complexity unless you need an exact model.",
    )
    p.add_argument(
        "--max-complexity",
        choices=("low", "medium", "high"),
        default=None,
        help="ceiling on the model tier a --complexity classification may resolve "
        "to (e.g. --max-complexity medium caps a 'high' classification down to "
        "sonnet). Default: unset, no ceiling -- --complexity high still reaches "
        "opus. Does not affect an explicit --model.",
    )
    p.add_argument(
        "--effort",
        choices=("low", "medium", "high", "xhigh", "max"),
        required=True,
        help="claude -p --effort reasoning-effort level for the spawned child. "
        "Required, with no inherit-the-parent fallback, on the same rationale as "
        "--complexity/--model (see resolve_model): an optional flag with a "
        "default degrades into an unconsidered default under time pressure. "
        "Rubric: low = cheap dispatch/retrieval/polling; medium = standard "
        "implementation or analysis (pick when unsure); high/xhigh = subtle "
        "reasoning, architecture, adversarial verification where correctness is "
        "load-bearing; max = rare, only for the most contested judgment calls.",
    )
    p.add_argument("--stage-index", type=int, default=None, help="index of the plan stage this spawn serves (optional; enables per-stage cost attribution)")
    p.add_argument(
        planning_only.FLAG,
        action="store_true",
        help="start the child only to plan the stage (agentctl dispatch --subplan-only): its brief "
        "says so, it gets read-only directories from the stage's grants and no allow rule or "
        "write access beyond its baseline, and it is never put in acceptEdits",
    )
    p.add_argument(
        "--session",
        default=None,
        help="engine session id owning this spawn; combined with --stage-index and "
        "a matching --kind, materializes the stage's engine-recorded grants "
        "(declared/derived/runtime) into --settings/--add-dir and into the "
        "prompt's File-access scope section. Read-only introspection "
        "(stage-grants) -- never grants the spawned child agentctl user-authority "
        "verbs itself.",
    )
    p.add_argument(
        "--state-root",
        type=Path,
        default=None,
        help="override the engine's state-store root used to resolve --session "
        "(defaults to the store's own default root; for tests/fixtures)",
    )
    p.add_argument(
        "--workdir",
        type=Path,
        default=None,
        help="child process working directory (must already exist); defaults to "
        "this process's own cwd when unset",
    )
    p.add_argument(
        "--allow-child-outside-project",
        default=None,
        metavar="REASON",
        help="let a spawn pass that is refused because the child's working directory is in no "
        "project (it would load none of the project's settings or hooks) while the parent "
        "session runs in a project that registers hooks; REASON must be non-blank and is "
        "recorded on the spawn's cost-log row",
    )
    p.add_argument(
        "--guard-exempt",
        action="append",
        type=Path,
        default=None,
        metavar="PATH",
        help="repeatable: one file whose own settings*.json guard deny is lifted (every "
        "other settings*.json stays denied; the .claude/.git guards are untouched). A "
        "relative PATH resolves against the child's working directory (--workdir, else "
        "this process's cwd); compared lexically, so spell it under the same root the "
        "repo-root/add_dir guards use. A '..' segment is refused",
    )
    p.add_argument(
        "--plan-brief",
        action="store_true",
        help="accepted for compatibility and ignored: a prompt never inlines the whole "
        "plan -- --stage-index projects that stage's brief, anything else gets the "
        "plan's summary, and the rest is read from the view directory the prompt names",
    )
    p.add_argument(
        "--plan-review",
        action="store_true",
        help="this thinker spawn reviews the plan named by --plan (a whole-plan or a stage-scoped "
        "review; --review-topo already says so). The cost row then carries `plan_review` and the "
        "sha256 of the plan file, which is how the child-start report ties the spawn's cost to the "
        "sub-plan version it reviewed; without it a thinker given --plan is no review in the cost "
        "log. Valid with --kind thinker only",
    )
    p.add_argument(
        "--view-root",
        type=Path,
        default=None,
        metavar="DIR",
        help="directory the plan view this prompt names is created under (default: "
        "the topo units root, $AGENTCTL_TOPO_UNITS_DIR when set)",
    )
    p.add_argument(
        "--continue-worktree",
        default=None,
        help="path of a prior dependent stage's linked worktree/branch to continue "
        "(threaded by `agentctl dispatch` for a stage that depends on a prior spawn "
        "stage); when set, the assembled prompt instructs the specialist to build on "
        "that worktree/branch instead of forking fresh",
    )
    p.add_argument(
        "--review-topo",
        default=None,
        metavar="<pair>",
        help="materialize and dispatch ONE base-service pair review (a pair id "
        "'<base>-<service>' such as '3-1', 'plan-7' or 'base-plan') instead of "
        "the whole-plan projection: the assembled prompt inlines "
        "the base's full brief, the service's declared product and the edge, "
        "and the child is granted read-only access to a per-pair view "
        "directory holding the service's FULL node file, reachable via one "
        "Read. Requires --kind thinker; refused together with --stage-index "
        "(it replaces that projection, not refines it). "
        "Splits a plan too large for one whole-plan review spawn -- "
        "scripts/plan-review-topological.py is the planned whole-plan driver "
        "that walks every pair through this flag.",
    )
    p.add_argument(
        "--review-topo-history",
        default=None,
        metavar="<file>",
        help="JSON file holding the `agentctl plan-review-pair-history` data payload "
        "for the --review-topo pair: the bundle then carries the pair's prior "
        "verdicts and concerns and the parts changed since, for a re-review. "
        "Only valid with --review-topo; the spawn stays session-free.",
    )
    p.add_argument(
        "--agreed-understanding",
        default=None,
        metavar="<sha256>",
        help="the digest of the order understanding the user agreed: a --review-topo bundle of "
        "unit:base or of a base-<s> pair carries the user-agreed label when this equals the "
        "plan's own understanding digest, and none otherwise. Only valid with --review-topo.",
    )
    p.add_argument(
        "--condition-session",
        default=None,
        metavar="<session>",
        help="the engine session whose decisions on binding conditions the plan content prints "
        "the conditions with (a --review-topo reviewer judges a condition as it now stands). "
        "Without it the spawn's --session, else its own contour's session, is read.",
    )

    def declared_size(value: str) -> int:
        try:
            lines = int(value)
        except ValueError:
            lines = -1
        if lines < 0:
            raise argparse.ArgumentTypeError(f"{value!r} is not a count of hand-written lines (0 or more)")
        return lines

    def size_flags(value: str) -> list[str]:
        flags = [f.strip().lower() for f in value.split(",") if f.strip()]
        unknown = [f for f in flags if f not in brief_order.size_flag_names()]
        if unknown:
            raise argparse.ArgumentTypeError(
                f"{', '.join(unknown)} is not a size flag; the accepted values are "
                f"{', '.join(brief_order.size_flag_names())} (comma separated)")
        return flags

    p.add_argument(
        "--declared-size",
        type=declared_size,
        default=None,
        metavar="<lines>",
        help="the orderer's declaration of the work's size in hand-written production lines. A "
        "spawn above the size line (config.md small-change-max-lines and the other signals "
        "of classify) must carry the five order parts as headed sections ('Place:', 'What is "
        "missing:', 'Product:', 'Acceptance checks:', 'Binding conditions:') or it is refused. "
        "Without this flag and --size-flags a spawn that executes no stage is small. Inside a "
        "stage's own declaration this only raises the class; 0 with no --size-flags lowers "
        "nothing there.",
    )
    p.add_argument(
        "--size-flags",
        type=size_flags,
        default=None,
        metavar="<flag>[,<flag>...]",
        help="the non-size signals that make the work substantive on their own, comma separated: "
        f"{', '.join(brief_order.size_flag_names())}. Judged with --declared-size (absent: zero "
        "lines) by classify.above_threshold.",
    )
    p.add_argument(
        "--runtime-host",
        choices=("claude", HOST_OPENCODE),
        default=None,
        help="the host that runs the child. Default: the session's bound host (AGENTCTL_RUNTIME_HOST), "
        "else claude. `opencode` spawns an `opencode run` child and is refused with a named reason, "
        "never replaced by a Claude child, when a precondition is missing.",
    )
    p.add_argument("--round-receipt", help="bind a dispatched review stage to its current inputs")
    p.add_argument("--handoff-preview", action="store_true",
                   help="inspect the stage as JSON without creating files or starting a child")
    p.add_argument("--dry-run", action="store_true", help="print the prompt and the command that would run, then exit")
    return p


# Task difficulty -> model. The manager judges difficulty per spawn; this is the
# primary lever (see --complexity). Aliases resolve to the latest of each family.
# The ladder deliberately terminates at opus: fable is a tier above it at 2x the
# per-token price, so routing any complexity band there is a spend decision for the
# user to make explicitly via `--model fable`, not a default.
COMPLEXITY_MODEL = {"low": "haiku", "medium": "sonnet", "high": "opus"}
COMPLEXITY_ORDER = ("low", "medium", "high")


def _clamp_complexity(complexity: str, ceiling: "str | None") -> str:
    """`complexity`, capped to `ceiling` on COMPLEXITY_ORDER (no-op if
    `ceiling` is None or complexity is already at/below it)."""
    if ceiling is None:
        return complexity
    if COMPLEXITY_ORDER.index(complexity) > COMPLEXITY_ORDER.index(ceiling):
        return ceiling
    return complexity


def resolve_model(args: argparse.Namespace) -> str:
    """Model alias for `claude -p --model`, by precedence:
    explicit --model (exact override, ignores --max-complexity) > --complexity,
    clamped by --max-complexity if set, mapped through COMPLEXITY_MODEL.

    --model and --complexity are a required mutually-exclusive pair (see
    build_parser) — there is no third "neither given" case, so this never
    inherits the parent's model."""
    if args.model:
        return args.model
    complexity = _clamp_complexity(args.complexity, args.max_complexity)
    return COMPLEXITY_MODEL[complexity]


# The ceiling constants and dispatch_prompt_ceiling_tokens/_chars live in
# lib/spawn_ceiling.py (imported at top of file), so agentctl.render reads the ceiling
# without loading this launcher; the names stay readable off this module.


def prompt_exceeds_ceiling(prompt: str, model: str | None = None) -> bool:
    """Whether the assembled prompt (stdin payload) is too large to safely
    spawn. Applies uniformly regardless of whether the size came from the
    brief or whole-plan path."""
    return len(prompt) > dispatch_prompt_ceiling_chars(model)


# KIND_BASELINES / SCRIPTS_DIR / the PLANNER_* rule constants now live in
# lib/kind_baselines.py (imported at top of file) so agentctl/cli.py can read
# them without loading this launcher module; re-exported here at module
# scope purely by virtue of that top-level import, so every existing
# caller/test that reads them off spawn-specialist.py (`MOD.KIND_BASELINES`
# via importlib) keeps working unchanged.

# The plan-artifact directory (lib.config_root.plans_dir()) is where a
# planner's SKILL.md tells it to write its deliverable and where a reviewer's
# SKILL.md tells it to read the plan under review — a contract naming a
# directory neither kind was ever granted. planner writes; thinker and
# code-reviewer only read, plus the one Bash prefix that lets a reviewer
# compute the plan's own sha256 to report in its REVIEW message (as a
# `Plan digest: <sha256>` line) — the reviewer never runs `agentctl
# plan-review --plan-digest` itself (that call needs --session, which a
# review spawn is never given; see plugins_review_dispatch.py's directive
# text), only the ROOT does, once the reviewer's digest is in hand. Rides
# the same --settings seam KIND_BASELINES uses, never settings/base.json.
#
# Three facts measured live against the CLI on 2026-08-05 (probes A-D in the
# stage-2 continuation), none of them documented anywhere the plan's authors
# could find beforehand:
#   - An ABSOLUTE path in a permission rule needs a DOUBLE leading slash. A
#     single leading "/" is read as relative to the project root, so
#     "Edit(/Users/.../plans/**)" matches nothing; "Edit(//Users/.../plans/**)"
#     matches. `plans_directory` already starts with "/", so the rule string
#     below prepends exactly one more.
#   - `Write(path)` rules are not matched by file permission checks at all —
#     the CLI says so itself: only `Edit(path)` rules are, and Edit rules
#     cover every file-editing tool. So the write grant is Edit-only.
#   - Every non-developer kind gets no --permission-mode flag
#     (resolve_permission_mode returns None), so it inherits whatever
#     defaultMode the harness settings declare — acceptEdits on this fleet —
#     under which --add-dir alone already makes a directory writable. An
#     allow-only payload therefore cannot express "read but not write"; the
#     read kinds need an explicit `Edit(...)` DENY alongside their `Read`
#     allow, or the grant is directional in name only.
#     CORRECTION (stage 6/7, probe-hook-decision-semantics.py's
#     `add_dir:default_write_add_dir` cell): that probe run's child had an
#     effective mode of plain `default`, under which a write add_dir's
#     Edit(...) allow rule did not let the child write. The probe measured
#     that one child, not the fleet's settings. resolve_permission_mode
#     therefore forces `acceptEdits` whenever engine_grants carries a
#     mode="write" add_dir, and write_grant_cwd_deny_rules denies the cwd for
#     kinds not trusted with unattended writes, so neither depends on the
#     inherited defaultMode.
#
# `developer` was excluded when the read kinds were first named, on the
# reasoning that an executor never needs to open the plan: assemble_prompt
# reads the file and embeds its full text, so the norm arrives with the brief.
# That holds only while the brief is still in context. Observed 2026-08-10: a
# stage-8 developer ran 11 minutes, was auto-compacted, lost the embedded plan,
# and had no way back to it — `Read` and `Bash cat` on the plans directory both
# refused, so it returned PERMISSION-REQUEST having written nothing ($6.50).
# Delivery once is not availability: the longer a spawn runs, the likelier it
# is to need its norm again and the likelier compaction has already taken it.
# So an executor reads for the same reason a reviewer does, and gets the same
# directional pair — the Edit DENY matters MORE here than for a reviewer, since
# an executor that could rewrite the plan it is executing would be editing the
# norm it is measured against.
PLANS_WRITE_KINDS = ("planner",)
PLANS_READ_KINDS = ("thinker", "code-reviewer", "developer")

# The memory curator's deliverable is memory leaves, so its Edit grant is the
# memory roots of the repo/worktree it runs in and nothing else: a wrong
# judgement then cannot reach code, instructions or config.
MEMORY_WRITE_KINDS = ("curator",)

# The only kind whose spawn inherits the target project's own
# `.claude/settings.local.json` permissions (see build_child_settings) —
# named the same way as the plans-access tuples above, rather than a
# hardcoded `kind == "developer"` check, so the grant is discoverable
# alongside its siblings and not a one-off literal buried in a function body.
PROJECT_SETTINGS_KINDS = ("developer",)

# Kinds that work read-only on a stage's norm and so need no stage grants of their own:
# a spawn of one of these linked to a stage of another executor is legitimate. A linked
# `--session` + `--stage-index` spawn of any other kind whose stage executor is not
# spawn:<kind> is refused: it would receive an empty grant set (see
# `load_engine_stage_grants`) and fail later on every rule.
REVIEW_KINDS = ("thinker", "code-reviewer")


def plans_permission_rules(kind: str, plans_directory: Path) -> tuple[list[str], list[str]]:
    """(allow, deny) permission rules granting `kind` access to
    `plans_directory`, in the direction that kind needs. Empty pair for a
    kind granted neither. A read kind's allow additionally carries the
    `Bash(shasum -a 256:*)` prefix, which is NOT confined to
    `plans_directory` — it hashes any file the child can already reach.

    Raises ValueError if `plans_directory` is not absolute."""
    if not plans_directory.is_absolute():
        raise ValueError(f"plans_directory must be absolute, got: {plans_directory}")
    base = f"/{plans_directory}/**"
    if kind in PLANS_WRITE_KINDS:
        return [f"Edit({base})"], []
    if kind in PLANS_READ_KINDS:
        return [f"Read({base})", "Bash(shasum -a 256:*)"], [f"Edit({base})"]
    return [], []


def memory_permission_rules(kind: str, workdir: Path) -> list[str]:
    """Edit allow rules granting `kind` its memory roots under `workdir`: the
    `memory-global/` directory and the project's `.claude/agent-memory/`, each
    only when present. Empty for a kind outside MEMORY_WRITE_KINDS."""
    if kind not in MEMORY_WRITE_KINDS:
        return []
    root = Path(os.path.abspath(workdir))
    candidates = (root / "memory-global", root / ".claude" / "agent-memory")
    return [f"Edit(/{memory_root}/**)" for memory_root in candidates if memory_root.is_dir()]


def parse_review_topo_pair(raw: str) -> str:
    """Return `--review-topo`'s value as the one pair id it names. Raises
    `ValueError` for a comma list — `--review-topo` names exactly one pair
    per spawn, never a batch; a whole-plan walk is a caller looping over
    spawns, not a wider value here. A comma-list is named explicitly in the
    message (as `--pairs`, the flag a future batch driver would use) rather
    than folded into the generic case, since a caller reaching for a list
    here is reaching for the wrong flag, not typing a malformed single id.
    Whether the id names a pair the plan has is `agentctl.plan.parse_pair`'s
    decision, taken once the plan is loaded."""
    if "," in raw:
        raise ValueError(
            f"--review-topo takes exactly one pair, not a comma list; a batch of pairs "
            f"is --pairs' job (not this flag), got: {raw!r}"
        )
    return raw


def review_topo_view_permission_rules(view_dir: Path) -> tuple[list[str], list[str]]:
    """(allow, deny) permission rules granting read-only access to a
    `--review-topo` pair's materialized view directory — mirrors
    `plans_permission_rules`' READ direction (`Read` allow paired with an
    `Edit` deny): `--add-dir` alone would otherwise make the directory
    writable under `acceptEdits` (see `resolve_permission_mode`).

    Raises ValueError if `view_dir` is not absolute."""
    if not view_dir.is_absolute():
        raise ValueError(f"view_dir must be absolute, got: {view_dir}")
    base = f"/{view_dir}/**"
    return [f"Read({base})"], [f"Edit({base})"]


_CHECK_INTERPRETERS = frozenset({"bash", "sh", "python3"})


def _check_script_operand(command: str) -> "str | None":
    """The absolute script path a single-segment `bash`/`sh`/`python3` call runs, else None."""
    if grants.top_level_segment_count(command) != 1:
        return None
    try:
        tokens = shell_tokens.separator_exact_split(command)
    except ValueError:
        return None
    script = tool_contracts.interpreter_script_operand(tokens, _CHECK_INTERPRETERS)
    return script if script is not None and os.path.isabs(script) else None


class _WithheldCheckDirs(NamedTuple):
    """Directories a `--review-topo` reviewer must not be granted, resolved once per spawn."""

    config_root: Path
    roots: tuple[Path, ...]
    subtree_roots: tuple[Path, ...]

    @classmethod
    def for_plan(cls, plan_path: Path) -> "_WithheldCheckDirs":
        resolve = lambda path: Path(path).resolve()  # noqa: E731
        plans_root, topo_root = resolve(plans_dir()), resolve(topo_units_root())
        return cls(
            config_root=resolve(agent_home()),
            roots=tuple(
                resolve(root) for root in (
                    tempfile.gettempdir(), Path.home(), agent_home(), plans_dir(),
                    plan_path.resolve().parent, topo_units_root(),
                )
            ),
            subtree_roots=(topo_root,),
        )

    def withholds(self, directory: Path) -> bool:
        """A filesystem root, a direct child of the config root, one of the roots (temp
        root, $HOME, config root, plans root, the plan file's directory, topo-units
        root), any ancestor of these (a grant there would open the whole tree under it),
        or a descendant of the topo-units root (per-unit view trees). A check directory
        below the plans root is granted: that is where a plan's own check scripts live."""
        if directory == Path(directory.anchor) or directory.parent == self.config_root:
            return True
        return (
            any(directory == root or directory in root.parents for root in self.roots)
            or any(root in directory.parents for root in self.subtree_roots)
        )


def review_check_scripts(plan, plan_path: Path) -> list[Path]:
    """Existing scripts the plan's `verify_command`, `negative_control` and `[[final_check]]`
    texts run, resolved through `..` and symlinks, that sit in a directory a reviewer may
    be granted (see `_WithheldCheckDirs.withholds`)."""
    texts = [
        text
        for stage in plan.stages
        for text in (stage.criterion.verify_command, stage.criterion.negative_control)
        if text
    ] + [check.command for check in plan.meta.final_check]
    withheld = _WithheldCheckDirs.for_plan(plan_path)
    scripts: set[Path] = set()
    for text in texts:
        operand = _check_script_operand(text)
        if operand is None:
            continue
        real = Path(os.path.realpath(operand))
        if real.is_file() and not withheld.withholds(real.parent):
            scripts.add(real)
    return sorted(scripts)


def review_check_script_dirs(scripts: list[Path]) -> list[Path]:
    """The directories a reviewer is granted read-only for `scripts` (`review_check_scripts`)."""
    return sorted({script.parent for script in scripts})


def check_scripts_brief_section(scripts: list[Path]) -> str:
    lines = [
        "## Readable check scripts",
        "",
        "The plan's checks run these scripts. You may read them (Read, Grep, Glob) and "
        "never edit them; their directories are granted read-only for this review.",
        "",
        *[f"- `{script}`" for script in scripts],
    ]
    return "\n".join(lines)


def plans_add_dir_args(kind: str, plans_directory: Path) -> list[str]:
    """`--add-dir` argv for `kind`, when it is granted access to `plans_directory`.

    A permissions.allow rule alone does not put a directory outside the
    child's cwd into its workspace — --add-dir is required too, or the child
    still prompts for a decision it cannot answer headlessly (see the plan's
    stage-2 material: instance 17's empty-output-file symptom)."""
    if kind in PLANS_WRITE_KINDS or kind in PLANS_READ_KINDS:
        return ["--add-dir", str(plans_directory)]
    return []


def _vcs_root(cwd: str) -> "str | None":
    """VCS root of `cwd`: git first, then arc (mirrors
    hook-scope-track.py::resolve_repo_root_vcs; duplicated rather than
    imported since that module is a standalone hook script, not a library)."""
    for probe in (["git", "rev-parse", "--show-toplevel"], ["arc", "root"]):
        try:
            out = subprocess.run(probe, cwd=cwd, capture_output=True, text=True, timeout=4)
        except Exception:
            continue
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    return None


def repo_root_add_dir_args(kind: str, cwd: str) -> list[str]:
    """`--add-dir` argv granting a `developer` spawn the same VCS-repo-root
    scope its parent session already has, when the spawn's cwd (the
    resolved `--workdir`, or the parent process's own cwd when unset — see
    `main`) sits strictly below that root.

    Difficulty removed: a monorepo mount can hold several product subtrees
    under one repo_root (e.g. `team-a/service` and a sibling
    `team-b/tool/...`). The parent session's own trust boundary
    (session_scope, repo_root-granular) already covers the whole mount, but a
    spawned developer's workspace defaults to just its cwd, so a stage whose
    declared deliverable legitimately lives in a sibling subtree hits a
    permission wall the parent was never actually going to hit. Granting
    repo_root here does not widen trust past what the parent already holds —
    it only propagates the parent's own already-established boundary down to
    the child. Scoped to `developer` only: read-only kinds (thinker,
    code-reviewer) don't write outside their brief, and `planner` writes only
    its own plan file (see PLANS_WRITE_KINDS)."""
    if kind != "developer":
        return []
    root = _vcs_root(cwd)
    if not root or os.path.normpath(root) == os.path.normpath(cwd):
        return []
    return ["--add-dir", root]


def repo_root_deny_rules(kind: str, cwd: str, exempt_abs_paths: "Sequence[str]" = ()) -> list[str]:
    """Guard `Edit` DENY rules for a `developer` spawn's VCS repo root
    (finding S10): under `acceptEdits`/`auto` permission modes a `developer`
    child's own cwd is already unguarded-writable with no `Edit` allow rule
    required, and `repo_root_add_dir_args` widens that further to the whole
    repo root when cwd sits strictly below it — either way the spawn reaches
    `.claude/`, `settings*.json` and `.git/` anywhere under the repo root
    with no guard, the same surface `stage_grant_rules` already denies for a
    declared WRITE add_dir. Mirrors that function's four-glob shape exactly.
    `exempt_abs_paths` are `write_guard_deny_rules` point exemptions, as
    absolute file paths; only those lexically under the repo root apply.

    Round-2 should-fix (S10 deny gap): this used to return `[]` whenever
    `repo_root_add_dir_args` did, which included the `cwd == root` case —
    but that case needs the SAME denies, not none: no `--add-dir` grant is
    needed to reach a directory the child already starts in, so the deny
    pairing must not be conditioned on that grant having fired. Fires
    whenever `cwd` sits inside a VCS repo (root found at all), independent
    of whether root strictly exceeds cwd."""
    if kind != "developer":
        return []
    root = _vcs_root(cwd)
    if not root:
        return []
    base = grants.rule_file_arg(root.rstrip("/"))
    return write_guard_deny_rules(base, _guard_exempt_rel_paths(base, exempt_abs_paths))


def write_guard_deny_rules(base: str, exempt_rel_paths: "Sequence[str]" = ()) -> list[str]:
    """The four guard `Edit` DENY globs — `.claude/`, `settings*.json`,
    `.git/` and `.git` anywhere below `base`, a `grants.rule_file_arg`
    prefix — that pair with every writable directory this module
    materializes: a declared WRITE add_dir (`stage_grant_rules`) and a
    `developer` spawn's VCS repo root (`repo_root_deny_rules`).
    The guard globs are spelled in this one function only.

    `exempt_rel_paths` names files, relative to `base`, whose own
    `settings*.json` guard is lifted — for a stage whose legitimate task is
    editing that one file. The single `settings*.json` glob is then replaced
    by the decomposition `_settings_guard_split` computes from the real
    directory tree, which still denies every other existing match; the
    other three guards are never affected."""
    subtrees, levels, files = _settings_guard_split(base, exempt_rel_paths)
    return [
        f"Edit({base}/**/.claude/**)",
        *(f"Edit({prefix}/**/settings*.json)" for prefix in subtrees),
        *(f"Edit({prefix}/settings*.json)" for prefix in levels),
        *(f"Edit({path})" for path in files),
        f"Edit({base}/**/.git/**)",
        f"Edit({base}/**/.git)",
    ]


_SETTINGS_GUARD_NAME_GLOB = "settings*.json"


class _ExemptNode(NamedTuple):
    dirs: "dict[str, _ExemptNode]"
    files: "set[str]"


def _settings_guard_split(base: str, exempt_rel_paths: "Sequence[str]") -> "tuple[list[str], list[str], list[str]]":
    """`(subtrees, levels, files)` rule prefixes that together deny Edit on
    every `settings*.json` under `base` except the exempted files:
    `subtrees` get the recursive glob, `levels` the same name glob within
    that one directory, `files` a literal deny. With no exemption this is
    `([base], [], [])`, the plain recursive glob.

    No single glob in this module's dialect can say "all but this file", so
    the exemptions are walked as a tree from `base`, listing each real
    directory on the way: every subdirectory off the exempted paths gets a
    recursive deny, every directory on them a same-level deny — or, in a
    directory that holds an exempted file, a literal deny per existing
    match. A directory that does not exist yet contributes no listing.
    What the listing cannot see is not denied: a directory, or a match
    beside an exempted file, created after the spawn starts. A listed name
    carrying a glob metacharacter is emitted with `*` in its place — a
    wider deny, never a narrower one, and one `_edit_deny_covers_allow`
    can still decide."""
    if not exempt_rel_paths:
        return [base], [], []
    root = _ExemptNode({}, set())
    for rel in exempt_rel_paths:
        parts = Path(rel).parts
        if not parts or Path(rel).is_absolute() or ".." in parts:
            raise grants.GrantValidationError(
                f"guard exemption {rel!r} must be a relative path with no '..' segment — refused"
            )
        node = root
        for part in parts[:-1]:
            node = node.dirs.setdefault(part, _ExemptNode({}, set()))
        node.files.add(parts[-1])

    subtrees: list[str] = []
    levels: list[str] = []
    files: list[str] = []

    def walk(prefix: str, node: _ExemptNode) -> None:
        try:
            entries = sorted(os.scandir(grants.rule_file_path(prefix)), key=lambda e: e.name)
        except OSError:
            entries = []
        for entry in entries:
            if entry.name not in node.dirs and entry.is_dir():
                subtrees.append(f"{prefix}/{_glob_safe_segment(entry.name)}")
        if node.files:
            for entry in entries:
                if entry.name in node.files or entry.is_dir():
                    continue
                if fnmatch.fnmatchcase(entry.name, _SETTINGS_GUARD_NAME_GLOB):
                    files.append(f"{prefix}/{_glob_safe_segment(entry.name)}")
        else:
            levels.append(prefix)
        for name in sorted(node.dirs):
            walk(f"{prefix}/{name}", node.dirs[name])

    walk(base, root)
    return subtrees, levels, files


def _glob_safe_segment(name: str) -> str:
    metachars = re.escape("".join(sorted(_UNDECIDABLE_GLOB_CHARS | {"*"})))
    return re.sub(f"[{metachars}]+", "*", name)


def _guard_exempt_rel_paths(base: str, exempt_abs_paths: "Sequence[str]") -> list[str]:
    """The `exempt_abs_paths` lexically under `base` (a
    `grants.rule_file_arg` prefix), relative to it."""
    base_path = grants.rule_file_path(base).rstrip("/")
    return [
        os.path.normpath(path)[len(base_path) + 1:]
        for path in exempt_abs_paths
        if os.path.normpath(path).startswith(base_path + "/")
    ]


def project_settings_permission_rules(project_settings_file: "Path | str | None") -> tuple[list[str], list[str]]:
    """(allow, deny) lifted from a target project's own `.claude/settings.local.json`
    `permissions.allow`/`permissions.deny` arrays — the same shape the harness
    itself reads for an ordinary (unspawned) session in that project.

    This is deliberately NOT `permissions_digest`/`--project-permissions`: that
    mechanism reads a `permissions/*.json` AUDIT-LOG file (pattern/granted_at/
    context records) and embeds a prose digest into the PROMPT — it never
    reaches the child's actual `--settings` grant, so a developer spawned with
    only that flag remains exactly as sandboxed as one spawned without it. A
    project that has already, deliberately, allow-listed its own build/test
    commands in `.claude/settings.local.json` gets no benefit from that
    grant unless those entries reach the `--settings` JSON directly, which is
    what this function is for (see dispatch-project-permissions leaf).

    Fails open to `([], [])` — a missing file, a directory, or unparseable /
    unexpected-shape JSON changes nothing rather than crashing the spawn; the
    project simply gets no extra grant, same as before this function existed.
    """
    if project_settings_file is None:
        return [], []
    # Accept either a Path or a bare str (the real call site always passes a
    # Path; a caller that already has the string form -- e.g. a test -- should
    # not have to know that distinction).
    try:
        data = json.loads(Path(project_settings_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    if not isinstance(data, dict):
        return [], []
    permissions = data.get("permissions")
    if not isinstance(permissions, dict):
        return [], []
    allow = permissions.get("allow", [])
    deny = permissions.get("deny", [])
    allow = [r for r in allow if isinstance(r, str)] if isinstance(allow, list) else []
    deny = [r for r in deny if isinstance(r, str)] if isinstance(deny, list) else []
    # Finding S10: these are literal Bash/Edit/etc rule strings straight from
    # a target project's own settings.local.json, never routed through the
    # validator before reaching the child's --settings -- a project's own
    # allow-list is not more trustworthy than a declared/derived/runtime
    # grant, so a rule validate_rule refuses (a wildcarded interpreter/wrapper,
    # `.claude`/`.git`/settings-file coverage, etc) must not pass through here
    # either. Only `allow` is filtered: a `deny` entry only narrows, so an
    # unparseable one is dropped harmlessly rather than refusing the whole
    # rule (deny's directory-glob shapes are exactly what validate_rule
    # categorically refuses -- see stage_grant_rules).
    allow = [r for r in allow if _validates(r)]
    return allow, deny


def _validates(rule: str) -> bool:
    try:
        grants.validate_rule(rule)
    except grants.GrantValidationError:
        return False
    return True


def stage_grant_rules(
    entries: list[dict],
    *,
    allow_provenance: "dict[str, str] | None" = None,
    deny_provenance: "dict[str, str] | None" = None,
    exempt_abs_paths: "Sequence[str] | None" = None,
) -> tuple[list[str], list[str]]:
    """(allow, deny) rule strings materialized from a flat stage-grants list
    (agentctl `cmd_stage_grants`'s `.data["grants"]` shape: each entry
    carries either `"rule"`, or `"path"`+`"mode"`, plus `"provenance"`).
    When `allow_provenance`/`deny_provenance` are given, every emitted allow
    / deny rule is recorded in its own side's map, in place, under the
    provenance of the entry that emitted it — the first entry wins for a
    rule two entries emit on the same side — so a refusal raised after the
    rules leave this function can still name the grant each came from. The
    sides are kept apart because one rule text can be an allow from one
    entry and a deny from another. A
    `"rule"` entry passes through
    `grants.validate_rule` here too — an engine grant is never trusted more
    than a declared one materialized straight from the plan TOML, per this
    module's own validate-at-every-entry-point invariant.

    A `path`+`mode` entry (an add_dir grant) is validated via
    `grants.validate_add_dir`, never `grants.validate_rule`: a directory-glob
    Edit/Read rule (`Edit(//<path>/**)`) is categorically refused by
    `grants.validate_rule` (unbounded/unpredictable path expansion — see its
    `_GLOB_METACHARS` check), so a `write` add_dir's ALLOW rule is
    synthesized directly here, from the plain path string
    `grants.validate_add_dir` already accepted, bypassing `validate_rule`
    entirely — `validate_add_dir`'s own write-mode checks (glob/absolute/
    `.git`/launch-surface) are what stand in for it. The synthesized allow
    is paired with the four guard DENYs of `write_guard_deny_rules`
    under the same prefix, since `--add-dir` alone would otherwise
    hand the child raw filesystem write into those without the kind's own
    baseline denies (which only ever cover this repo's and the plans dir's
    own such paths, never an arbitrary declared add_dir).

    A `read` add_dir pairs with a synthesized Edit DENY only, mirroring
    `plans_permission_rules`' own directional-pair pattern. A read deny
    that overlaps a write allow from the same list must not be emitted: the
    Claude client resolves a rule present in both lists as DENY, with no
    diagnostic, so it would silently void a write grant the plan's owner
    issued. Each add_dir is therefore canonicalized once into a
    `(base, mode)` pair — `_canonical_add_dir_base`, which refuses a base
    it cannot compare — and each read is decided by COVERAGE against the
    list's write entries (`_read_add_dir_needs_deny`):

    - a read whose base is, or is under, some write's base is covered: the
      write allow already spans it and the read grant only puts the
      directory in the child's workspace, so it emits no deny;
    - an uncovered read whose base contains some write's base raises
      `GrantShadowError`: its deny would punch a hole in the middle of that
      write allow, and neither grant subsumes the other;
    - any other read emits its deny, exactly as a lone read does.

    Containment is by path segment (`/a2` is not under `/a`), and nesting
    between two reads or between two writes is never a conflict — each
    keeps its own rule. A write's ALLOW plus its four guard denies are
    emitted unconditionally, whatever reads share the list, and
    `GrantShadowError` is raised only once every entry has validated. The
    read DENY is never passed through `grants.validate_rule` (deny rules
    are outside its scope by design; `grants.validate_grants` itself
    iterates only `allow` and `add_dirs`), so the same glob shape that
    would refuse an allow rule is fine here.

    `exempt_abs_paths` are `write_guard_deny_rules` point exemptions, as
    absolute file paths; each write's guards apply those lexically under
    its base, and an exemption under no write's base is unused."""
    validated: list[str | _AddDir] = []
    provenances: list[str] = []
    for entry in entries:
        rule = entry.get("rule")
        if rule is not None:
            grants.validate_rule(rule)
            validated.append(rule)
            provenances.append(entry.get("provenance", "unknown"))
            continue
        path = entry.get("path")
        mode = entry.get("mode")
        if path is None or mode is None:
            continue
        grants.validate_add_dir(path, mode)
        validated.append(_AddDir(_canonical_add_dir_base(path), mode, entry.get("provenance", "unknown")))
        provenances.append(entry.get("provenance", "unknown"))
    add_dirs = [item for item in validated if isinstance(item, _AddDir)]

    allow: list[str] = []
    deny: list[str] = []
    for item, entry_provenance in zip(validated, provenances):
        allow_start, deny_start = len(allow), len(deny)
        if not isinstance(item, _AddDir):
            allow.append(item)
        elif item.mode == "write":
            allow.append(f"Edit({item.base}/**)")
            deny.extend(write_guard_deny_rules(item.base, _guard_exempt_rel_paths(item.base, exempt_abs_paths or ())))
        elif _read_add_dir_needs_deny(item, add_dirs):
            deny.append(f"Edit({item.base}/**)")
        if allow_provenance is not None:
            for rule in allow[allow_start:]:
                allow_provenance.setdefault(rule, entry_provenance)
        if deny_provenance is not None:
            for rule in deny[deny_start:]:
                deny_provenance.setdefault(rule, entry_provenance)
    return allow, deny


def stage_grant_add_dir_args(entries: list[dict]) -> list[str]:
    """`--add-dir` argv for every `path`+`mode` entry in a flat stage-grants
    list — a permissions.allow rule alone does not put a directory outside
    the child's cwd into its workspace (same reasoning as
    `plans_add_dir_args`)."""
    args: list[str] = []
    for entry in entries:
        path = entry.get("path")
        mode = entry.get("mode")
        if path is None or mode is None:
            continue
        grants.validate_add_dir(path, mode)
        args.extend(["--add-dir", path])
    return args


def _paths_from_add_dir_argv(argv: list[str]) -> list[str]:
    """Recover the bare directory paths from a flat `["--add-dir", path, ...]`
    argv list (the shape every `*_add_dir_args` helper returns), for the
    prompt's File-access scope section, which lists paths, not argv."""
    return argv[1::2]


def stage_grant_provenance_lines(entries: list[dict]) -> list[str]:
    """One `<destination> — <provenance>` markdown bullet per stage-grant
    entry, for `assemble_prompt`'s File-access scope section — the brief
    arrives with not just WHAT it may access but WHY (declared by the plan
    author, derived from its own verify_command/output_artifacts, or
    granted at runtime for this one stage)."""
    lines = []
    for entry in entries:
        dest = entry.get("rule") or f"{entry.get('path')} ({entry.get('mode')})"
        lines.append(f"- `{dest}` — {entry.get('provenance', 'unknown')}")
    return lines


class GrantShadowError(ValueError):
    """An Edit allow the child was granted would lie under an Edit deny
    that voids it, detected in one of three places. Across sources, early:
    another source (the plans-dir deny, a target project's own deny) has
    already denied Edit onto a directory a write add_dir lands in — the two
    grants only meet inside `build_child_settings`, since each source
    validates independently and neither knows about the other's rules
    (`_check_write_add_dirs_not_shadowed`). Within one `stage_grant_rules`
    entry list: a read add_dir's base strictly contains the write's and no
    write covers the read (`_read_add_dir_needs_deny`). Across the finished
    payload, last: any Edit deny covers an Edit allow entirely, whatever
    either one's source (`_check_no_allow_fully_denied`)."""


def _deny_rule_directory_prefix(deny_rule: str) -> "str | None":
    """The absolute directory `deny_rule` denies Edit onto, if `deny_rule`
    is an `Edit(//<prefix>/**)` glob deny; `None` for any other shape
    (a single-file deny, a non-Edit rule, ...) — those can never shadow an
    entire add_dir."""
    parsed = grants.rule_program_and_arg(deny_rule)
    if parsed is None or parsed[0] != "Edit":
        return None
    tool_arg = parsed[1]
    if not tool_arg.startswith("//") or not tool_arg.endswith("/**"):
        return None
    return grants.rule_file_path(tool_arg[: -len("/**")])


def _is_strictly_under(child_base: str, parent_base: str) -> bool:
    """Path-segment containment on two `grants.rule_file_arg`-encoded bases:
    `//a/b` is under `//a`, `//a2` is not."""
    return child_base.startswith(parent_base.rstrip("/") + "/")


class _AddDir(NamedTuple):
    base: str
    mode: str
    provenance: str


def _canonical_add_dir_base(path: str) -> str:
    """`path` as a `grants.rule_file_arg` base, with `.` segments and
    repeated or trailing slashes collapsed by `Path` — the normalization
    `_check_write_add_dirs_not_shadowed` also compares with. A `..` segment
    is refused rather than collapsed: lexical collapse names a different
    directory once any segment is a symlink, and this module never resolves
    the filesystem, so such a base cannot be compared with another."""
    normalized = Path(path)
    if ".." in normalized.parts:
        raise grants.GrantValidationError(
            f"add_dir {path!r} has a '..' segment, so its base cannot be compared "
            f"with other add_dir bases without resolving the filesystem — refused"
        )
    return grants.rule_file_arg(str(normalized))


def _read_add_dir_needs_deny(read: _AddDir, add_dirs: list[_AddDir]) -> bool:
    """Whether `read` still needs its own Edit deny beside the write entries
    of `add_dirs` — the coverage rule `stage_grant_rules` documents: False
    when a write covers it, `GrantShadowError` when it strictly contains a
    write instead, True otherwise."""
    writes = [d for d in add_dirs if d.mode == "write"]
    if any(read.base == w.base or _is_strictly_under(read.base, w.base) for w in writes):
        return False
    for write in writes:
        if _is_strictly_under(write.base, read.base):
            raise GrantShadowError(
                f"write add_dir {grants.rule_file_path(write.base)!r} "
                f"(provenance {write.provenance}) is nested under read add_dir "
                f"{grants.rule_file_path(read.base)!r} (provenance {read.provenance}) — "
                f"the read's Edit deny would shadow part of the write's Edit allow; refused"
            )
    return True


def _check_write_add_dirs_not_shadowed(entries: list[dict], existing_deny: list[str]) -> None:
    """Refuse a `write` add_dir entry whose path is-or-is-under a directory
    an already-accumulated deny rule covers — materializing the ALLOW
    anyway would silently lose to a later-applied deny at best, and at
    worst the two-rule ordering the harness resolves is not something this
    module controls, so the shadow is refused outright rather than
    trusted to resolve safely."""
    for entry in entries:
        if entry.get("mode") != "write":
            continue
        path = entry.get("path")
        if path is None:
            continue
        norm_path = str(Path(path))
        for deny_rule in existing_deny:
            prefix = _deny_rule_directory_prefix(deny_rule)
            if prefix is None:
                continue
            if norm_path == prefix or norm_path.startswith(prefix.rstrip("/") + "/"):
                raise GrantShadowError(
                    f"write add_dir {path!r} is shadowed by existing deny rule "
                    f"{deny_rule!r} — refused"
                )


_UNDECIDABLE_GLOB_CHARS = frozenset("?[]{}!")


def _edit_rule_absolute_path(rule: str) -> "str | None":
    """The absolute path glob an `Edit(//<path>)` rule names; `None` for a
    rule whose extent this module cannot decide — another tool, a
    project-relative or `~` path, a glob metacharacter other than `*`."""
    parsed = grants.rule_program_and_arg(rule)
    if parsed is None or parsed[0] != "Edit" or not parsed[1].startswith("//"):
        return None
    path = grants.rule_file_path(parsed[1])
    if any(ch in path for ch in _UNDECIDABLE_GLOB_CHARS):
        return None
    return path


def _edit_glob_regex(glob_path: str) -> "re.Pattern[str] | None":
    """`glob_path` as a regex over absolute paths: a `**` segment matches
    zero or more whole segments, `*` matches within one segment. `None`
    for a shape with no such reading (an empty segment, `**` fused into a
    longer segment)."""
    parts = []
    for segment in glob_path[1:].split("/"):
        if segment == "**":
            parts.append("(?:/[^/]+)*")
        elif not segment or "**" in segment:
            return None
        else:
            parts.append("/" + "[^/]*".join(re.escape(piece) for piece in segment.split("*")))
    return re.compile("".join(parts))


def _edit_deny_covers_allow(deny_rule: str, allow_rule: str) -> bool:
    """Whether every path `allow_rule` grants Edit on is also matched by
    `deny_rule`. Decided only for an allow naming one exact path or one
    whole subtree (`<path>/**`); anything undecidable counts as not
    covered, so it is never refused. A deny ending in `/**` covers the
    whole subtree of every path it matches; any other deny covers only the
    exact paths it matches, so it can void a single-path allow but never a
    subtree allow."""
    deny_path = _edit_rule_absolute_path(deny_rule)
    allow_path = _edit_rule_absolute_path(allow_rule)
    if deny_path is None or allow_path is None:
        return False
    if allow_path.endswith("/**"):
        allow_path = allow_path[: -len("/**")]
        if not deny_path.endswith("/**"):
            return False
    if "*" in allow_path:
        return False
    pattern = _edit_glob_regex(deny_path)
    return pattern is not None and pattern.fullmatch(allow_path) is not None


PROJECT_SETTINGS_SOURCE = "project_settings_permission_rules"


def _check_no_allow_fully_denied(
    allow: list[str], deny: list[str], allow_source: dict[str, str], deny_source: dict[str, str]
) -> None:
    """Refuse a finished permissions payload in which some Edit deny covers
    an Edit allow entirely: the Claude client resolves deny over allow with
    no diagnostic, so the allow would be void. A deny covering only part of
    an allow is the guard denies' ordinary job and is never refused. Both
    rules are named with their source, each looked up on its own side —
    the provenance of the grant entry that produced the rule, or the name
    of the function that emitted a rule no entry produced.

    A pair whose allow AND deny both come from the target project's own
    `settings.local.json` (`PROJECT_SETTINGS_SOURCE`) is only warned about
    on stderr, not refused: that pair is not the orchestrator's to fix, and
    the parent session in that project already runs with the same dead
    allow. Refusing it would fail every developer spawn into the project. A
    pair with only one side from project settings is still refused — the
    other side is ours."""
    for allow_rule in allow:
        for deny_rule in deny:
            if not _edit_deny_covers_allow(deny_rule, allow_rule):
                continue
            allow_from = allow_source.get(allow_rule, "unknown")
            deny_from = deny_source.get(deny_rule, "unknown")
            if allow_from == PROJECT_SETTINGS_SOURCE and deny_from == PROJECT_SETTINGS_SOURCE:
                print(
                    f"spawn-specialist: warning: Edit allow {allow_rule!r} is entirely covered by "
                    f"Edit deny {deny_rule!r}, so the allow is void — both come from the target "
                    f"project's own settings.local.json, so the spawn proceeds",
                    file=sys.stderr,
                )
                continue
            raise GrantShadowError(
                f"Edit allow {allow_rule!r} "
                f"(source {allow_from}) "
                f"is entirely covered by Edit deny {deny_rule!r} "
                f"(source {deny_from}) "
                f"— the client resolves deny over allow, so the allow would be void; refused"
            )


def build_child_settings(
    kind: str,
    plans_directory: "Path | None" = None,
    project_settings_file: "Path | None" = None,
    engine_grants: "list[dict] | None" = None,
    workdir: "str | None" = None,
    evidence_dir: "str | None" = None,
    guard_exempt_paths: "list[str] | None" = None,
) -> dict:
    """Child `--settings` payload: the auto-compaction window pin for every kind
    (both forms, mirroring settings/base.json — the env key wins in the client's
    window resolution, the top-level key is the settings-path fallback), plus
    every kind's `KIND_BASELINES` grant (uniform for all kinds — no
    kind-gate here; `KIND_BASELINES.get(kind, KIND_BASELINES["default"])`
    covers an unknown kind too), plus the plans-directory grant for the
    kinds that need it, plus — for kind=="developer" only — the target
    project's own `.claude/settings.local.json` permissions.allow/deny (see
    project_settings_permission_rules): a spawned developer inherits the
    same project-scope grants an interactive session in that project
    already has, instead of being limited to the fleet-wide developer
    baseline, which is scoped to this repo's own verifiers and knows
    nothing about a target project's build/test commands. Plus, when
    `engine_grants` is given (the stage's own declared/derived/runtime
    grant set — see `load_engine_stage_grants`), those too.

    `grants.validate_rule` gates the baseline and `engine_grants` sources
    directly here — the four categories the stage-grants model actually
    names (baseline/declared/derived/runtime) — plus `project_allow`, which
    `project_settings_permission_rules` now validates entry-by-entry itself
    before returning (a lifted project rule is not more trustworthy than a
    declared/derived/runtime one). `plans_allow` is the one remaining
    exemption: its directory-glob rule shape (`Read(//<dir>/**)`)
    `grants.validate_rule` categorically refuses — see `stage_grant_rules` —
    so it keeps its own, separate acceptance path rather than being routed
    through the same validator.

    `workdir`, when given, feeds `repo_root_deny_rules` (finding S10): for a
    `kind=="developer"` spawn whose cwd sits below its VCS root,
    `repo_root_add_dir_args` already grants that whole root via `--add-dir`
    (see `main`'s call site) — this pairs that grant with the same guard
    DENYs a declared WRITE add_dir gets, so the widened filesystem surface
    doesn't reach `.claude/`, `settings*.json` or `.git/` unguarded.

    `guard_exempt_paths` (absolute file paths) lift the `settings*.json`
    guard off those files only, in both the engine grants' write guards and
    the repo-root guards — see `write_guard_deny_rules`. The evidence
    directory's guards never take them.

    `workdir` also feeds `write_grant_cwd_deny_rules` (round-2 should-fix
    S1): when a `mode="write"` engine grant forces `acceptEdits` on a kind
    that isn't already trusted with unattended writes, that mode alone
    would make the whole cwd writable, not just the granted directory --
    the deny it adds here narrows back to the grant, and runs BEFORE
    `_check_write_add_dirs_not_shadowed` below so a write add_dir that
    itself sits under cwd is refused rather than silently shadowed.

    Once every source has contributed, `_check_no_allow_fully_denied`
    refuses the payload if any Edit deny covers an Edit allow entirely —
    it runs last because a deny from any source, the repo-root guards
    included, can void an allow from any other. Each rule is recorded with
    its source as it is added, in a map for its own side, so the refusal
    names both even when the allow and the deny are the same rule text."""
    settings: dict = {
        "env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(SPAWN_AUTOCOMPACT_WINDOW_TOKENS)},
        "autoCompactWindow": SPAWN_AUTOCOMPACT_WINDOW_TOKENS,
    }
    allow: list[str] = []
    deny: list[str] = []
    allow_source: dict[str, str] = {}
    deny_source: dict[str, str] = {}

    def add_allow(rules: list[str], source: str, per_rule: "dict[str, str] | None" = None) -> None:
        allow.extend(rules)
        for rule in rules:
            allow_source.setdefault(rule, (per_rule or {}).get(rule, source))

    def add_deny(rules: list[str], source: str, per_rule: "dict[str, str] | None" = None) -> None:
        deny.extend(rules)
        for rule in rules:
            deny_source.setdefault(rule, (per_rule or {}).get(rule, source))

    baseline = baseline_for_workdir(kind, workdir)
    for rule in baseline:
        grants.validate_rule(rule)
    add_allow(baseline, "baseline_for_workdir")
    if kind in PROJECT_SETTINGS_KINDS:
        project_allow, project_deny = project_settings_permission_rules(project_settings_file)
        add_allow(project_allow, PROJECT_SETTINGS_SOURCE)
        add_deny(project_deny, PROJECT_SETTINGS_SOURCE)
    if plans_directory is not None:
        plans_allow, plans_deny = plans_permission_rules(kind, plans_directory)
        add_allow(plans_allow, "plans_permission_rules")
        add_deny(plans_deny, "plans_permission_rules")
    if workdir is not None:
        add_allow(memory_permission_rules(kind, Path(workdir)), "memory_permission_rules")
    add_deny(write_grant_cwd_deny_rules(kind, engine_grants, workdir), "write_grant_cwd_deny_rules")
    if engine_grants:
        _check_write_add_dirs_not_shadowed(engine_grants, deny)
        engine_allow_provenance: dict[str, str] = {}
        engine_deny_provenance: dict[str, str] = {}
        engine_allow, engine_deny = stage_grant_rules(
            engine_grants,
            allow_provenance=engine_allow_provenance,
            deny_provenance=engine_deny_provenance,
            exempt_abs_paths=guard_exempt_paths,
        )
        add_allow(engine_allow, "stage_grant_rules", engine_allow_provenance)
        add_deny(engine_deny, "stage_grant_rules", engine_deny_provenance)
    if evidence_dir:
        ev_entries = [{"path": evidence_dir, "mode": "write", "provenance": "evidence_dir"}]
        _check_write_add_dirs_not_shadowed(ev_entries, deny)
        ev_allow_provenance: dict[str, str] = {}
        ev_deny_provenance: dict[str, str] = {}
        ev_allow, ev_deny = stage_grant_rules(
            ev_entries, allow_provenance=ev_allow_provenance, deny_provenance=ev_deny_provenance
        )
        add_allow(ev_allow, "stage_grant_rules", ev_allow_provenance)
        add_deny(ev_deny, "stage_grant_rules", ev_deny_provenance)
    if workdir is not None:
        add_deny(repo_root_deny_rules(kind, workdir, guard_exempt_paths or ()), "repo_root_deny_rules")
    _check_no_allow_fully_denied(allow, deny, allow_source, deny_source)
    permissions: dict = {}
    if allow:
        permissions["allow"] = allow
    if deny:
        permissions["deny"] = deny
    if permissions:
        settings["permissions"] = permissions
    return settings


def load_engine_stage_grants(
    session_id: str,
    stage_index: int,
    kind: str,
    state_root: "Path | None" = None,
) -> "list[dict] | None":
    """The stage's effective grant set (declared + derived + unconsumed
    runtime) from the agentctl engine, or `None` when `kind` disagrees with
    the stage's own declared executor (a spawn whose --kind is not this
    stage's authorized actor gets no engine grants — its KIND_BASELINES-only
    settings are all it receives) or the session/stage cannot be resolved.

    Direct in-process import of `agentctl.cli`/`agentctl.store`, mirroring
    this file's existing `agentctl.plan`/`agentctl.render` import
    precedent, rather than a subprocess call to the `agentctl` CLI
    executable — spawn-specialist.py already trusts the engine's Python
    surface directly for the plan-brief projection, so the grant read uses
    the same seam instead of introducing a second, shell-mediated one."""
    data = _stage_grants_data(session_id, stage_index, state_root)
    if data is None or data.get("executor") != f"spawn:{kind}":
        return None
    return data.get("grants", [])


def _stage_grants_data(session_id: str, stage_index: int, state_root: "Path | None") -> "dict | None":
    """The engine's `stage-grants` answer for the stage (its `executor` and `grants`), or `None`
    when the session or the stage cannot be resolved."""
    from agentctl import cli as agentctl_cli
    from agentctl.store import FileStateStore

    store = FileStateStore(state_root) if state_root is not None else FileStateStore()
    try:
        directive = agentctl_cli.cmd_stage_grants(
            argparse.Namespace(session=session_id, stage=stage_index, json=True),
            store=store,
        )
    except KeyError:
        return None
    return directive.data if directive.ok else None


def load_review_read_dirs(
    session_id: str,
    stage_index: int,
    kind: str,
    state_root: "Path | None" = None,
) -> list[str]:
    """The directories a review kind reads the stage's work in: every directory the stage's
    grants name, whatever the mode, offered as read only (`child_permission_settings` pairs each
    with `Read` allow and `Edit` deny). Empty for a kind that is not a review kind, for a stage
    the kind executes itself (it holds the stage's own grants then), and when the stage cannot be
    resolved. The stage's allow rules, its VCS resources and the executor's own plan and evidence
    directories are not here: they are what carrying the stage out needs, and a review does not."""
    if kind not in REVIEW_KINDS:
        return []
    data = _stage_grants_data(session_id, stage_index, state_root)
    if data is None or data.get("executor") == f"spawn:{kind}":
        return []
    paths: list[str] = []
    for entry in data.get("grants", []):
        path = entry.get("path")
        mode = entry.get("mode")
        if path is None or mode is None:
            continue
        grants.validate_add_dir(path, "read")
        if any(ch in path for ch in "*?[]{}"):
            # a `Read` allow built on a glob path would name more than the stage declared
            continue
        if path not in paths:
            paths.append(path)
    return paths


def executor_of_stage(store, session_id: str, stage_index: int) -> "str | None":
    """The executor the engine's state declares for the stage (`in_thread` or
    `spawn:<kind>`), or `None` when the session or the stage cannot be read."""
    try:
        return store.load(session_id).stage(stage_index).actor.executor
    except Exception:
        return None


def parent_difficulty_env_value(
    session_id: "str | None",
    state_root: "Path | None" = None,
) -> "str | None":
    """`<session>:<uid>:<level>` naming the open difficulty of the engine session this
    spawn works for, or `None` when it has none (or the session cannot be read). The
    child engine adopts it at classify, so a difficulty opened inside the child nests
    under the one that caused the spawn and the child's own difficulty levels continue
    from the parent's. Same in-process engine seam as load_engine_stage_grants; a
    missing or unreadable session -- whatever the way it is unreadable -- is no reason
    to fail the spawn."""
    if not session_id:
        return None
    from agentctl.store import FileStateStore

    store = FileStateStore(state_root) if state_root is not None else FileStateStore()
    try:
        state = store.load(session_id)
    except Exception:
        return None
    if state is None or state.difficulty is None:
        return None
    return format_parent_difficulty(session_id, state.difficulty.uid, state.difficulty.level)


def session_recursion_depth(
    session_id: "str | None",
    state_root: "Path | None" = None,
) -> int:
    """The `recursion_depth` the engine recorded for `session_id`, 0 when the session is
    absent or unreadable. A child's `AGENT_RECURSION_DEPTH` is set only by this wrapper,
    so a session whose spawn did not pass through it (the autostart hook) has the depth
    only in its engine state; the cap reads both."""
    if not session_id:
        return 0
    from agentctl.store import FileStateStore

    store = FileStateStore(state_root) if state_root is not None else FileStateStore()
    try:
        state = store.load(session_id)
    except Exception:
        return 0
    return state.recursion_depth if state is not None else 0


def _session_plan(state):
    """The session's plan document -- the live plan path first, the approved snapshot as
    the fallback -- or `None` when neither loads. The snapshot lives in the state directory,
    so its references resolve against the registered plan path, from the object store."""
    if state.plan_path:
        try:
            return load_plan(state.plan_path)
        except (OSError, PlanError):
            pass
    if state.plan_snapshot_path:
        try:
            return plan_store.load_baseline(state.plan_snapshot_path, state.plan_path)
        except (OSError, PlanError):
            pass
    return None


def _stage_norm(doc, stage_index: int) -> "StageNorm | None":
    stages = {s.index: s for s in doc.stages}
    stage = stages.get(stage_index)
    if stage is None:
        return None
    suppliers = {e.on: stages[e.on] for e in stage.supplies if e.on in stages}
    return StageNorm.from_stage(stage, suppliers, doc=doc)


def _linked_session(session_id: "str | None", state_root: "Path | None", depth: int = 0):
    """`(state, plan document)` of a session that carries a `parent_link` and whose
    plan loads, else `None`. A session nobody linked (no state, or a state without a
    `parent_link`) is silently never subject to the delegation checks below. A session
    whose state fails to load while the spawn is at `depth >= 1`, or a linked one whose
    plan will not load, cannot be checked either -- the checks refuse on evidence, not
    on missing evidence -- but that is a skipped safety check, so it is reported on
    stderr rather than passing as an unlinked spawn. It is not refused: a spawn that
    cannot read its own state is no proof of a loop or a widening, and refusing would
    park every linked stage behind a transient read error."""
    if not session_id:
        return None
    from agentctl.store import FileStateStore

    store = FileStateStore(state_root) if state_root is not None else FileStateStore()
    try:
        state = store.load(session_id)
    except Exception as exc:
        if depth >= 1:
            print(
                f"warning: delegation checks (norm-loop, grant-widening) skipped: state of "
                f"session {session_id} unreadable at depth {depth}: {exc}",
                file=sys.stderr,
            )
        return None
    if state is None or not state.parent_link:
        return None
    doc = _session_plan(state)
    if doc is None:
        print(
            f"warning: delegation checks (norm-loop, grant-widening) skipped: the plan of "
            f"linked session {session_id} does not load",
            file=sys.stderr,
        )
        return None
    return state, doc


def norm_loop_ancestor(linked, stage_index: int) -> "dict | None":
    """The lineage entry whose `norm_digest` equals the digest of the stage this spawn
    would delegate, or `None`. Exact digest equality is the whole rule: a re-framed task
    (different norm, same intent) is the child's own `loop_self_check` perception."""
    state, doc = linked
    norm = _stage_norm(doc, stage_index)
    if norm is None:
        return None
    digest = norm.norm_digest()
    for entry in state.parent_link.get("norm_lineage") or []:
        if entry.get("norm_digest") == digest:
            return entry
    return None


def _grant_key(entry: dict) -> tuple:
    return ("rule", entry["rule"]) if entry.get("rule") else ("add-dir", entry.get("path"), entry.get("mode"))


def _grant_text(entry: dict) -> str:
    if "resource" in entry:
        return "vcs_ref {op} {remote}:{ref}".format(**entry["resource"])
    return entry["rule"] if entry.get("rule") else f"--add-dir {entry.get('path')}:{entry.get('mode')}"


def uncovered_grants(linked, stage_index: int, engine_grants: "list[dict]") -> "list[dict]":
    """The entries of `engine_grants` that exceed the authority `linked`'s session holds:
    its adopted handoff grants plus the unconsumed runtime grants a user resolved on
    this stage. An entry is covered when it is identical to a covering entry, or when it
    resolves to a non-empty set of resources every one of which a resource of some
    covering entry covers (an unresolved entry -- a wildcard-tail Bash rule -- only by
    identity, and an entry resolving to no resource at all is never vacuously covered).
    The protected permission surfaces bound `covers` exactly as the autonomy boundary
    does.

    Runtime grants the agent itself materialized (`granted_by == "agent"`) never count,
    as in `cli._effective_stage_grants_for_self_grant`: otherwise an agent self-grant
    would widen what it may delegate with no user decision in the chain. A `scope:
    "once"` entry does count while unconsumed, unlike that function: this set exists to
    honour the user's decision on exactly this refusal, whose offered options include
    `once`, and `cmd_dispatch` consumes a once grant after the dispatch that used it."""
    from agentctl import cli as agentctl_cli
    from agentctl import order_approvals
    from agentctl import plan_resources
    from agentctl import resources as agentctl_resources
    from agentctl.plan import _venue_for
    from agentctl.state import AGENT_ACTOR

    state, doc = linked
    covering = list(state.parent_link.get("grants") or [])
    covering += [
        e for e in state.runtime_grants.get(str(stage_index), [])
        if not e.get("consumed") and (e.get("granted_by") or "").strip().casefold() != AGENT_ACTOR
    ]
    granted_resources = [e for e in covering if "resource" in e]
    covering = [e for e in covering if "resource" not in e]
    covering_keys = {_grant_key(e) for e in covering}
    venue = _venue_for(doc)
    protected = agentctl_resources.protected_permission_surfaces(
        repo_root=state.repo_root, delivery_worktree=state.delivery_worktree,
        ledger_dir=str(order_approvals._root(None)),
    )

    def resolved(entry: dict):
        if entry.get("rule"):
            res = plan_resources.resolve_rule_grant(entry["rule"], venue)
        else:
            res = plan_resources.resolve_add_dir_grant(entry["path"], entry["mode"])
        return res.resources if res.status == "resolved" else None

    covering_resources: list = []
    for entry in covering:
        covering_resources.extend(resolved(entry) or [])

    out = []
    for entry in engine_grants:
        if _grant_key(entry) in covering_keys:
            continue
        needed = resolved(entry)
        if needed and all(
            any(agentctl_cli._covers_resource(held, want, protected) for held in covering_resources)
            for want in needed
        ):
            continue
        out.append(entry)
    covering_resources += agentctl_cli.handoff_vcs_resources(state.parent_link)
    for entry in granted_resources:
        try:
            covering_resources.append(agentctl_resources.resource_from_dict(entry["resource"]))
        except ValueError:
            continue
    for want in _stage_branch_resources(state, stage_index):
        if not any(agentctl_cli._covers_resource(held, want, protected) for held in covering_resources):
            out.append({"resource": agentctl_resources.resource_to_dict(want)})
    return out


def _stage_branch_resources(state, stage_index: int) -> list:
    """DR-P's commit/push resources of the stage the delegation hands a child, exactly as
    frozen at approve; a session that froze none hands out none."""
    from agentctl import cli as agentctl_cli
    from agentctl import plan_resources
    from agentctl import resources as agentctl_resources
    from agentctl.state import CheckVenue

    resource_set = plan_resources.resource_set_from_entries(
        [], state.stage(stage_index), state.resolve_check_venue(CheckVenue.DELIVERY.value),
        agentctl_cli.stage_branch_resources(state, stage_index))
    return [r for r in resource_set.resources
            if isinstance(r, agentctl_resources.VcsRefResource) and r.op in ("commit", "push")]


# A branch name the rule text carries verbatim: no shell or rule metacharacter can reach it.
_PUSH_RULE_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def push_allow_rules(linked, stage_index: "int | None", kind: str) -> "list[str]":
    """One exact `Bash(git push <remote> <branch>)` allow rule per frozen DR-P push resource of
    the delegated stage. The resource-grant hook abstains on every line that may run git, so
    the static allow list alone decides a push; without this rule a developer could not push
    its own branch. Colon-less, so the harness matches only that spelling. A colon-less push
    is remapped by `push.default=upstream` and by `remote.<r>.push`, so the rule is rendered
    only while the venue's git config passes the resolver's own `_push_config_blocker`. A branch
    whose name carries anything outside `_PUSH_RULE_BRANCH`, or a blocked config, gets no rule,
    with the reason on stderr."""
    if linked is None or stage_index is None or kind != "developer":
        return []
    from agentctl import segment_resolver
    from agentctl.state import CheckVenue

    state, _ = linked
    venue = state.resolve_check_venue(CheckVenue.DELIVERY.value)
    rules = []
    for resource in _stage_branch_resources(state, stage_index):
        if resource.op != "push":
            continue
        if not (_PUSH_RULE_BRANCH.match(resource.remote) and _PUSH_RULE_BRANCH.match(resource.ref)):
            print(
                f"note: no push rule for {resource.remote}/{resource.ref}: the name carries a "
                "character outside [A-Za-z0-9._/-], which a rule text cannot carry safely",
                file=sys.stderr,
            )
            continue
        blocker = segment_resolver._push_config_blocker(venue, resource.remote, True)
        if blocker is not None:
            print(f"note: no push rule for {resource.remote}/{resource.ref}: {blocker}", file=sys.stderr)
            continue
        rule = f"Bash(git push {resource.remote} {resource.ref})"
        grants.validate_rule(rule)
        rules.append(rule)
    return rules


def grant_widening_refusal(linked, stage_index: int, kind: str, uncovered: "list[dict]") -> str:
    """The `PERMISSION-REQUEST:` block a refused delegation prints on stdout. The
    `Refusal: grant-widening` line is what the engine's dispatch route keys on; the
    `Rule:` lines name each uncovered entry so a user decision can grant exactly them."""
    state, _ = linked
    lines = [
        "PERMISSION-REQUEST:",
        f"Action: delegate stage {stage_index} to a {kind} child with {len(uncovered)} grant(s) "
        f"beyond the authority session {state.session_id} was handed",
        "Why: a delegated stage may not hold more authority than the stage that spawned this "
        "session was granted; the entries below are not covered by that handoff or by a "
        "user-resolved runtime grant",
        "Fallback if denied: stop the step",
        "Refusal: grant-widening",
        f"Session: {state.session_id}",
        f"Handoff-sha256: {state.parent_link.get('sha256')}",
    ]
    lines += [f"Rule: {_grant_text(e)}" for e in uncovered if "resource" not in e]
    lines += [
        "Resource: vcs_ref {op} {remote}:{ref}".format(**e["resource"])
        for e in uncovered if "resource" in e
    ]
    return "\n".join(lines) + "\n"


def norm_handoff_record(
    session_id: str,
    stage_index: int,
    kind: str,
    depth: int,
    engine_grants: "list[dict] | None",
    *,
    store,
    workdir: "str | None" = None,
    permission_mode: "str | None" = None,
    hand_subplan: bool = False,
) -> "dict | None":
    """The handoff record for the stage this spawn works for, or `None` when the
    session, its plan or the stage is unavailable (the spawn is then not linked).
    `hand_subplan` puts the stage's approved sub-plan block on the record: only the spawn
    that carries the stage out (`hands_approved_subplan`) is handed it, any other spawn on the
    stage gets the record it always did.
    Writes nothing: the caller writes the record (`norm_handoff.write_record`) once the
    brief has assembled. Same in-process engine seam as
    `load_engine_stage_grants`; never touches the parent session's state file.
    `workdir` and `permission_mode` are where the child runs and the mode it was given:
    only `acceptEdits` makes the whole workdir writable, so only then is it in the set."""
    from agentctl import cli as agentctl_cli
    from agentctl import plan_resources
    from agentctl.state import CheckVenue

    state = store.load(session_id)
    if state is None:
        return None
    doc = _session_plan(state)
    norm = _stage_norm(doc, stage_index) if doc is not None else None
    if norm is None:
        return None
    try:
        closure = stage_closure_digest(doc, stage_index)
    except PlanError:
        closure = None
    resource_set = plan_resources.resource_set_from_entries(
        engine_grants, state.stage(stage_index), state.resolve_check_venue(CheckVenue.DELIVERY.value),
        agentctl_cli.stage_branch_resources(state, stage_index),
    )
    if workdir and workdir_baseline_applies(kind, permission_mode, engine_grants):
        plan_resources.add_workdir_write(resource_set, workdir)
    resource_set = resource_set.to_dict()
    return norm_handoff.build_record(
        parent_session=session_id,
        stage_index=stage_index,
        kind=kind,
        norm=norm,
        grants=engine_grants,
        depth=depth,
        parent_lineage=(state.parent_link or {}).get("norm_lineage"),
        closure_digest=closure,
        resources=resource_set["resources"],
        rule_patterns=resource_set["rule_patterns"],
        launch_dir=workdir or None,
        parent_level=len(state.plan_stack),
        approved_subplan=_approved_subplan_for(state, stage_index, store) if hand_subplan else None,
    )


def hands_approved_subplan(kind: str, planning_only: bool, stage_executor: "str | None") -> bool:
    """Whether a spawn of `kind` is the one that carries the stage out, and so is handed the stage's
    approved sub-plan and starts executing it: the stage's own executor kind, in a work spawn. A
    review spawn, a `--planning-only` consult and a kind the stage does not name execute nothing
    of the stage; a block on their record would start them on the stage's work."""
    return (kind not in REVIEW_KINDS and not planning_only
            and stage_executor is not None and stage_executor == f"spawn:{kind}")


def _approved_subplan_for(state, stage_index: int, store) -> "dict | None":
    """The block `sub_plan.approved_for_handoff` gives for the stage, None when it gives none or
    the parent's records cannot be read: the spawn is never refused for it, the child then starts
    as it always did."""
    from agentctl import sub_plan

    try:
        return sub_plan.approved_for_handoff(state, stage_index, store)
    except Exception:
        return None


def keep_held_block_when_parent_unreadable(record: dict, prior, parent_session: str,
                                           stage_index: int, store, *, hand_subplan: bool = True) -> None:
    """A re-dispatch of a child that started on the approved sub-plan, when the parent's records
    cannot be read now: the child's adopted block stays what it was (written into the fresh
    record), because an unreadable parent says nothing about the approval -- unlike a parent that
    reads and holds no approved record, whose record carries no block and so withdraws the start.
    The block is kept only where the child would start on the completed record
    (`norm_handoff.child_starts_approved`): when the stage's norm has changed since, the block was
    approved for another norm and is not renewed. Changes `record` in place; a child that did not
    start approved, a readable parent, or a spawn that is not handed the block (`hand_subplan`
    false) leaves it."""
    from agentctl import sub_plan

    if not hand_subplan or not norm_handoff.started_approved(prior):
        return
    try:
        sub_plan.read(store.load(parent_session), stage_index, store)
    except Exception:
        held = dict(norm_handoff.approved_block(prior.parent_link))
        held_norm = (prior.parent_link or {}).get("norm_digest")
        if record.get("norm_digest", held_norm) == held_norm:
            record["approved_subplan"] = held


def own_contour_allow_rule() -> str:
    """The one permission rule a linked child receives for driving its own session: the
    channel script by absolute path. Never an `agentctl-cli.py` rule — the verbs the
    channel runs are user-authority verbs `grants.validate_rule` refuses to allow."""
    return f"Bash(python3 {Path(SCRIPTS_DIR) / 'agentctl-own.py'}:*)"


def own_plan_allow_rule(session_id: str) -> str:
    """The Edit rule that lets a linked child write its own plan file and nothing else.
    Emitted here, at the seam, and not through `grants.validate_rule`: a declared rule
    under the agent home stays refused, so this path is granted only to the child it
    belongs to."""
    return f"Edit(/{own_plan_path(session_id)})"


def own_contour_review_command() -> str:
    """The topological review driver by absolute path, in own mode. `--own` is part of
    the granted prefix so the child's grant covers own mode only: the driver then
    reaches the engine only through the channel, and refuses to run when
    `AGENTCTL_OWN_SESSION` is unset — the mode never depends on how the harness
    matches an env-prefixed command."""
    return f"python3 {Path(SCRIPTS_DIR) / 'plan-review-topological.py'} --own"


def own_contour_review_rule() -> str:
    """The rule that lets a linked child review its own plan; its reviewers are
    spawned unlinked."""
    return f"Bash({own_contour_review_command()}:*)"


RESOURCE_GRANT_HOOK_MATCHER = "Bash|Edit|Write|MultiEdit|NotebookEdit|Read"
# Probe-only (stage 21, rule 8): a dedicated spawn whose extra-rows file must carry a row distinct from
# the resource-grant one, so the probe's `patterns_visible` leg can observe "the spawn's extra rows are
# loaded for that call id" on a leg that isn't vacuously empty by the resource-grant kill switch. No
# production caller ever sets this.
PATTERNS_MARKER_ROW_ENV = "AGENT_OPENCODE_PROBE_PATTERNS_MARKER"
PATTERNS_MARKER_ROW_MATCHER = "Edit|Write"


def resource_grant_hook_command() -> str:
    """`-I` keeps the hook off `PYTHONPATH`, the user site and the working directory: the hook runs
    inside the child's cwd, where a planted module would otherwise shadow a stdlib import."""
    return f"python3 -I {Path(SCRIPTS_DIR) / 'hook-resource-grant-check.py'}"


def child_permission_settings(
    kind: str,
    plans_directory: "str | None",
    project_settings: "str | None",
    engine_grants: "list[dict] | None",
    *,
    workdir: "str | None",
    evidence_dir: "str | None",
    guard_exempt_paths,
    read_dirs: "list[Path]",
    own_session: "str | None",
    push_rules: "Sequence[str]" = (),
) -> dict:
    """The child's `--settings` payload before the hook is registered: the kind baseline, the
    stage grants, the read-only view directories, the exact own-branch push rules
    (`push_allow_rules`) and, for a linked child (`own_session` set), the own-contour rules.
    Raises `GrantShadowError` when a rule is shadowed by a deny. One builder
    for the spawn and for the test support that rebuilds a child, so the record's
    `permissions_allow` cannot drift from the settings the child really gets."""
    settings = build_child_settings(
        kind, plans_directory, project_settings, engine_grants,
        workdir=workdir, evidence_dir=evidence_dir, guard_exempt_paths=guard_exempt_paths,
    )
    permissions = settings.setdefault("permissions", {})
    for read_dir in read_dirs:
        read_allow, read_deny = review_topo_view_permission_rules(read_dir)
        permissions.setdefault("allow", []).extend(read_allow)
        permissions.setdefault("deny", []).extend(read_deny)
    if push_rules:
        denies = permissions.get("deny", [])
        _check_no_allow_fully_denied(
            list(push_rules), denies, {rule: "push_allow_rules" for rule in push_rules},
            {rule: "child settings" for rule in denies},
        )
        permissions.setdefault("allow", []).extend(push_rules)
    if own_session is not None:
        own_plan_rule = own_plan_allow_rule(own_session)
        denies = permissions.get("deny", [])
        _check_no_allow_fully_denied(
            [own_plan_rule], denies, {own_plan_rule: "own_plan_allow_rule"},
            {rule: "child settings" for rule in denies},
        )
        permissions.setdefault("allow", []).extend(
            [own_contour_allow_rule(), own_contour_review_rule(), own_plan_rule]
        )
    return settings


def attach_child_permission_surface(record: dict, settings: dict, add_dir_paths: "list[str]") -> None:
    """Put on the handoff record what the harness will decide with: the child's final
    `permissions.allow` and the directories it is started with. The resource-grant hook denies
    only on a record that carries both."""
    record["permissions_allow"] = list(settings.get("permissions", {}).get("allow", []))
    record["add_dirs"] = list(add_dir_paths)


def register_resource_grant_hook(settings: dict, timeout_s: int) -> None:
    """Add the resource-grant PreToolUse hook to a linked child's `--settings`. The harness
    kills a hook after `timeout_s` and falls through, so the hook's own judge budget is
    derived from the same number."""
    settings.setdefault("hooks", {}).setdefault("PreToolUse", []).append({
        "matcher": RESOURCE_GRANT_HOOK_MATCHER,
        "hooks": [{"type": "command", "command": resource_grant_hook_command(), "timeout": timeout_s}],
    })


def load_or_create_evidence_dir(
    session_id: str,
    stage_index: int,
    kind: str,
) -> "str | None":
    """The stage's durable evidence directory (agentctl.cli.evidence_dir_for),
    created if absent, for a `kind == "developer"` spawn only — mirrors
    load_engine_stage_grants's in-process-import pattern and its
    kind-gating, but is deliberately NOT folded into that function's own
    grant computation: the directory is spawn-time-only (an --add-dir plus
    a synthetic write grant applied straight to this child's --settings),
    never touching PlanDoc/derive_stage_grants, so it cannot move an
    already-approved plan's grants_sha256. Returns None for any other kind.
    Raises agentctl.cli.EvidenceDirError when the directory itself is
    unusable — the caller fails the spawn loudly on that, rather than
    silently proceeding without evidence. Purely path-derived from
    session_id/stage_index — no session-state lookup, hence no state_root —
    since the directory must be creatable before dispatch necessarily
    reflects the stage in progress."""
    if kind != "developer":
        return None
    from agentctl import cli as agentctl_cli

    path = agentctl_cli.evidence_dir_for(session_id, stage_index)
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def _project_dir_name(cwd: str) -> str:
    """Directory name the harness uses under `<config root>/projects/` for a
    given cwd — every byte outside `[A-Za-z0-9]` (path separators, dots,
    tildes) becomes `-`, mirroring the harness's own encoding."""
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def _iter_workdir_transcripts(workdir: str) -> list[Path]:
    """Every `*.jsonl` transcript (including per-session `subagents/` ones)
    under the `--workdir`-scoped project directory, across all config roots.

    Scoping by workdir — rather than scanning every project directory and
    picking the globally freshest file — is what makes discovery correct when
    an unrelated session is writing its own transcript concurrently: that
    session's project directory is a different one (unless it shares this
    exact workdir), so its transcript is never a candidate here regardless of
    its mtime.
    """
    name = _project_dir_name(workdir)
    out: list[Path] = []
    for root in projects_roots():
        out.extend((root / name).glob("**/*.jsonl"))
    return sorted(out)


def resumable_child_session(
    store, parent_session: str, stage_index: int, workdir: str, norm_digest: str,
):
    """`(session, transcript, state, kind)` of the linked child last spawned for the parent
    stage when a re-dispatch can resume it, else None (the spawn then mints a fresh
    session). `state` is the child's engine session state, None when its engine never
    started; `kind` the spawn kind its child-session record names, None when it names none.

    Resumable only when this spawn runs in the workdir it ran in, its engine session is
    neither RESOLVED nor CLOSED (closed by `close-child` as superseded), its transcript is
    under that workdir's project directory, and either
    the norm it adopted is the stage's current norm (`norm_digest`) or it escalated
    exactly that adopted norm to this parent stage (`Difficulty.escalated_to`) and the
    parent has since fixed it. Any other changed norm mints a fresh session: the engine
    never replaces an adopted `parent_link`, so a child resumed after an unrelated norm
    change would keep working to the old one. A resume after a fix has its link renewed
    by `refresh_resumed_child_link` before the child runs. The harness stores and
    resumes a conversation through the project directory named after the cwd, so a
    resume anywhere else, or without the transcript, has nothing to continue."""
    record = norm_handoff.read_child_session(store.root, parent_session, stage_index)
    if record is None or record["workdir"] != workdir:
        return None
    session = record["session"]
    try:
        state = store.load(session)
    except Exception:
        return None
    if state is not None and state.node in (Node.RESOLVED.value, Node.CLOSED.value):
        return None
    link = state.parent_link if state is not None else None
    if link is not None and link.get("norm_digest") != norm_digest:
        escalated = state.difficulty.escalated_to if state.difficulty is not None else {}
        escalated_this_norm = (
            escalated.get("parent_session") == parent_session
            and escalated.get("stage_index") == stage_index
            and escalated.get("norm_digest") == link.get("norm_digest")
        )
        if not escalated_this_norm:
            return None
    name = _project_dir_name(workdir)
    for root in projects_roots():
        transcript = root / name / f"{session}.jsonl"
        if transcript.is_file():
            return session, transcript, state, record["kind"]
    return None


#: Nodes a session has reached only through its approval; a refreshed norm needs a new one.
_APPROVED_NODES = frozenset({
    Node.APPROVED.value, Node.PARTITIONED.value, Node.EXECUTING.value,
    Node.VERIFYING.value, Node.RESOLUTION.value,
})


def refresh_resumed_child_link(store, state, env_value: str, *, keep_approval: bool = False) -> None:
    """Replace the `parent_link` of a resumed child with the handoff `env_value` now names.
    After the parent fixed the norm the child escalated, the child's plan must be approved
    again (its approval covered the old norm): the node an approved session had reached (or
    was parked from) returns to PLAN_READY. With `keep_approval` (the norm is unchanged, only
    the record's settings are renewed) the approval and the node stay. Runs before the child
    starts, so the engine's own adoption (which keeps a link it holds) sees the renewed one."""
    adopted, reason = norm_handoff.verify_env_value(env_value)
    if adopted is None:
        raise ValueError(f"fresh handoff does not verify: {reason}")
    old = state.parent_link or {}
    was_started = norm_handoff.started_approved(state)
    state.parent_link = adopted
    state.recursion_depth = adopted["depth"]
    if keep_approval:
        state.log("norm_handoff_refreshed", parent_session=adopted["parent_session"],
                  stage_index=adopted["stage_index"], old_norm_digest=old.get("norm_digest"),
                  norm_digest=adopted["norm_digest"])
        store.save(state)
        return
    if was_started:
        # The start stands on the block the old link held; without it nothing approved the
        # session, so it returns to the state a session adopting a handoff without the block
        # begins in and plans (or classifies) as any child does.
        state.approval = GateRecord(state.approval.name)
        state.stages, state.current_stage = [], None
        state.weight_class = state.route = None
        # A difficulty open over the withdrawn start (a routed departure) names a norm the
        # parent has since changed; the session restarts without a cycle to close it in.
        _archive_difficulty(state)
        state.node = Node.CLASSIFIED.value
        state.log("norm_handoff_refreshed", parent_session=adopted["parent_session"],
                  stage_index=adopted["stage_index"], old_norm_digest=old.get("norm_digest"),
                  norm_digest=adopted["norm_digest"], start_withdrawn=True)
        store.save(state)
        return
    state.approval = GateRecord(state.approval.name)
    if state.node in _APPROVED_NODES:
        state.node = Node.PLAN_READY.value
        state.current_stage = None
    elif state.node == Node.BLOCKED.value and state.blocked_from in _APPROVED_NODES:
        state.blocked_from = Node.PLAN_READY.value
        state.current_stage = None
    state.log("norm_handoff_refreshed", parent_session=adopted["parent_session"],
              stage_index=adopted["stage_index"], old_norm_digest=old.get("norm_digest"),
              norm_digest=adopted["norm_digest"])
    store.save(state)


def _snapshot_transcripts(workdir: str) -> set[Path]:
    """Set of the `--workdir`-scoped project's `*.jsonl` transcripts that exist
    right now, across both config roots — a child spawned by a bare-`claude`
    manager writes under the HARNESS root, so reading only the agent root made
    the diff below always empty."""
    return set(_iter_workdir_transcripts(workdir))


def _discover_transcript_path(workdir: str, known_before: set[Path], timeout: float = 10.0) -> Path | None:
    """Find a new transcript under the `--workdir`-scoped project directory that
    didn't exist before the spawn. Polls every 0.5s up to `timeout` seconds.

    Filtering by "not in known_before" avoids picking up a transcript this same
    workdir's project directory already held from an earlier spawn. Returns the
    freshest new jsonl, or None on timeout.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        candidates: list[tuple[float, Path]] = []
        for p in _iter_workdir_transcripts(workdir):
            if p in known_before:
                continue
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            candidates.append((mtime, p))
        if candidates:
            candidates.sort(reverse=True)
            return candidates[0][1]
        time.sleep(0.5)
    return None


def _load_json_payload(text: str) -> "dict | None":
    """Best-effort JSON parse of the child's stdout. None on any parse
    failure (empty stdout from a communicate() exception, truncated output,
    plain-text output) — every caller already has a degrade path for "no
    payload"."""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None


def final_result_grace_s(environ=None) -> float:
    """`FINAL_RESULT_GRACE_S`, or the non-negative number of seconds in the environment
    variable `FINAL_RESULT_GRACE_ENV` when it holds one."""
    raw = (environ if environ is not None else os.environ).get(FINAL_RESULT_GRACE_ENV, "").strip()
    try:
        grace = float(raw)
    except ValueError:
        return FINAL_RESULT_GRACE_S
    return grace if math.isfinite(grace) and grace >= 0 else FINAL_RESULT_GRACE_S


def _final_result_payload(text: str) -> "dict | None":
    payload = _load_json_payload(text)
    return payload if isinstance(payload, dict) and payload.get("type") == "result" else None


def communicate_until_final_result(
    proc: subprocess.Popen, prompt: str, grace_s: float,
    *, limit: opencode_cost.SpendLimit | None = None, timeout_s: float | None = None,
) -> "tuple[str, str, bool, dict | None]":
    """`(stdout, stderr, reaped, final_result)` of a child fed `prompt` on stdin. Unlike
    `Popen.communicate`, which returns only when every pipe reaches EOF -- a pipe any
    process the child started can hold open -- this returns once the child's final
    result line has been read and the child has exited or `grace_s` has passed; a child
    still alive then is reaped with its whole process group (`reaped`). `final_result`
    is that line parsed, None when the child printed none; a child that prints no final
    result is waited for as `communicate` does. For a metered OpenCode stream,
    a spend stop replaces final-result detection and has no grace period."""
    if getattr(proc, "stdout", None) is None:
        # A process without a stdout pipe cannot be read incrementally.
        stdout_text, stderr_text = proc.communicate(input=prompt)
        return stdout_text, stderr_text, False, None
    out_chunks: list[str] = []
    err_chunks: list[str] = []
    final_seen = threading.Event()
    final_result: "list[dict]" = []

    def feed() -> None:
        try:
            proc.stdin.write(prompt)
            proc.stdin.flush()
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def read_stdout() -> None:
        for line in proc.stdout:
            out_chunks.append(line)
            if limit is not None:
                if limit.observe(line):
                    final_seen.set()
                continue
            if not final_seen.is_set() and line.rstrip().endswith("}"):
                payload = _final_result_payload(line)
                if payload is not None:
                    final_result.append(payload)
                    final_seen.set()

    def read_stderr() -> None:
        for line in proc.stderr:
            err_chunks.append(line)

    feeder = threading.Thread(target=feed, daemon=True)
    out_reader = threading.Thread(target=read_stdout, daemon=True)
    err_reader = threading.Thread(target=read_stderr, daemon=True)
    for thread in (feeder, out_reader, err_reader):
        thread.start()
    deadline = None if timeout_s is None else time.monotonic() + timeout_s
    while out_reader.is_alive() and not final_seen.is_set():
        if deadline is not None and time.monotonic() >= deadline:
            proc_tree.kill_tree(proc)
            raise subprocess.TimeoutExpired(proc.args, timeout_s)
        out_reader.join(timeout=0.05)
    reaped = False
    if final_seen.is_set():
        try:
            proc.wait(timeout=0 if limit is not None else grace_s)
        except subprocess.TimeoutExpired:
            proc_tree.kill_tree(proc)
            reaped = True
        out_reader.join(timeout=_PIPE_DRAIN_S)
        if out_reader.is_alive():
            proc_tree.kill_tree(proc)
            out_reader.join(timeout=_PIPE_DRAIN_S)
        err_reader.join(timeout=_PIPE_DRAIN_S)
    elif deadline is not None:
        # A marker retry can close stdout while the client or a descendant
        # still holds stderr. Keep the retry's original wall-clock deadline.
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        err_reader.join(timeout=max(0.0, deadline - time.monotonic()))
        if err_reader.is_alive():
            raise subprocess.TimeoutExpired(proc.args, timeout_s)
    else:
        err_reader.join()
        proc.wait()
    return "".join(out_chunks), "".join(err_chunks), reaped, (final_result[0] if final_result else None)


def resolve_child_session_id(stdout_text: str, transcript_path: "Path | None") -> "str | None":
    """Child spawn's session id, for scope deregistration on exit.

    The result JSON's session_id field wins — it's authoritative and
    available even when transcript discovery timed out. The transcript
    filename stem is the fallback (the harness names each transcript
    <session-id>.jsonl), recovering the id when stdout never parsed as JSON,
    e.g. the child was killed before writing a result.
    """
    payload = _load_json_payload(stdout_text)
    if payload:
        sid = payload.get("session_id")
        if sid:
            return str(sid)
    return transcript_path.stem if transcript_path is not None else None


def deregister_child_scope(
    session_id: "str | None", scopes_dir: "Path" = registry.DEFAULT_SCOPES_DIR
) -> None:
    """Remove the child spawn's scope registration on exit, so a dead
    session never blocks a writer for the rest of its heartbeat TTL (stage
    1's pid probe narrows that window; this closes it outright for the
    common supervised-exit case, leaving TTL/probe expiry as the fallback
    for a supervisor that itself dies mid-spawn).

    Best-effort: an unresolved session_id or any deregistration failure is
    swallowed and logged to stderr — it must never affect the spawn's own
    exit code.
    """
    if not session_id:
        return
    try:
        registry.delete(scopes_dir, session_id)
    except Exception as exc:  # noqa: BLE001 - must never affect the spawn's own exit code
        print(
            f"spawn-specialist: scope deregistration failed for session {session_id}: {exc}",
            file=sys.stderr,
        )


def write_grant_forces_accept_edits(kind: str, engine_grants: "list[dict] | None") -> bool:
    """True exactly when a `mode="write"` entry in `engine_grants` is the
    reason `resolve_permission_mode` returns `acceptEdits` for `kind` --
    i.e. `kind` is not already trusted (`_ACCEPT_EDITS_TRUSTED_KINDS`, the
    set granted `acceptEdits` unconditionally) but
    gets the wide mode anyway because of the grant. Shared with
    `build_child_settings` (via `write_grant_cwd_deny_rules`) so the mode
    that got forced and the deny rule narrowing it back down are computed
    from the same condition."""
    if kind in _ACCEPT_EDITS_TRUSTED_KINDS:
        return False
    return bool(engine_grants) and any(e.get("mode") == "write" for e in engine_grants)


def workdir_baseline_applies(kind: str, permission_mode: str, engine_grants: "list[dict] | None") -> bool:
    """True when the child can write its workdir by the resolved mode alone: `acceptEdits`
    that no `mode="write"` grant forced (a forced one is narrowed back by
    `write_grant_cwd_deny_rules`, so the workdir is not writable there)."""
    return permission_mode == "acceptEdits" and not write_grant_forces_accept_edits(kind, engine_grants)


def write_grant_cwd_deny_rules(
    kind: str, engine_grants: "list[dict] | None", cwd: "str | None"
) -> list[str]:
    """Edit DENY covering the spawn's entire `cwd` (round-2 should-fix S1):
    when a `mode="write"` engine grant forces `acceptEdits` for a kind that
    is not already trusted with unattended writes
    (`write_grant_forces_accept_edits`), `acceptEdits` alone makes that
    kind's ENTIRE cwd writable with no allow rule required -- far wider
    than the one directory the grant actually names. Denying the whole cwd
    narrows the mode back down to exactly the declared grant.

    This only makes sense when the grant's own write add_dir sits OUTSIDE
    `cwd` -- a write add_dir under `cwd` would be immediately shadowed by
    this same deny, so `build_child_settings` applies this deny before
    `_check_write_add_dirs_not_shadowed` runs, and that check refuses the
    grant outright rather than silently materializing a no-op."""
    if not write_grant_forces_accept_edits(kind, engine_grants):
        return []
    if cwd is None:
        return []
    base = grants.rule_file_arg(str(Path(cwd)).rstrip("/"))
    return [f"Edit({base}/**)"]


def resolve_permission_mode(
    args: argparse.Namespace, engine_grants: "list[dict] | None" = None
) -> str:
    """Pick the permission mode passed to `claude -p`.

    Default policy: the developer and tech-writer specializations need
    unattended Read/Grep/Write in a trusted local mount, so use `acceptEdits`
    — the narrowest mode granting exactly that. Every other kind — including
    thinker/planner/code-reviewer and any kind outside KIND_BASELINES — gets
    `default` (interactive-prompt semantics), since they are mostly read-only
    and any write they need goes through an explicit, reviewable grant
    instead.

    NOT bypassPermissions, for two independent reasons. It is far wider than the
    need: it waives EVERY permission class, not only file writes. And on a fleet
    whose managed layer sets `permissions.disableBypassPermissionsMode`, asking for
    it is silently ignored and the child falls back to the settings `defaultMode` —
    so a spawn that LOOKED unattended in fact ran under prompts nobody could answer.
    That pair cost a ~40-minute six-spawn deadlock on 2026-08-04, and the flag being
    inert is precisely why it misdirected the diagnosis. `acceptEdits` is narrower
    AND actually takes effect.

    Any capability beyond file writes belongs in an explicit, reviewable grant
    (`KIND_BASELINES`), never in a blanket waiver. `--permission-mode` itself is
    narrowed at the CLI layer to `default`/`plan` only — the wider modes below
    are resolved here, never accepted as a caller-supplied flag value.

    A `mode="write"` add_dir entry in `engine_grants` also forces `acceptEdits`,
    for any kind, not only developer/tech-writer. `probe-hook-decision-semantics.py`'s
    `add_dir:default_write_add_dir` cell measured that a write add_dir's own
    `Edit(//path/**)` allow rule is NOT honored under plain `default` mode — the
    write into the granted directory silently failed even though `--add-dir` and
    the allow rule were both present (docs/components/settings-and-permissions.md
    § Hook decision semantics). Under `acceptEdits`, `--add-dir` alone already
    makes a directory writable (finding from the stage-2 probes, still holding),
    so the same allow/deny rule pair now materializes real write access instead of
    silently granting nothing — a `grant_covers_call` classification built on the
    old `default`-mode assumption would misread this gap as a `planning_miss`
    rather than the `materialization_defect` it actually was.

    User-supplied `--permission-mode` always wins -- but when it does so
    over a `mode="write"` engine grant, that grant's own allow rule was
    measured (see above) to silently fail to materialize under `default`,
    and `plan` mode blocks writes outright, so the caller is warned rather
    than left to discover a silently-dropped grant later (round-2
    should-fix S1).
    """
    if getattr(args, "planning_only", False):
        if args.permission_mode not in (None, *planning_only.READ_ONLY_MODES):
            raise SystemExit(
                f"spawn-specialist: {planning_only.FLAG} cannot be combined with --permission-mode "
                f"{args.permission_mode!r}: a planning child runs in one of "
                f"{', '.join(planning_only.READ_ONLY_MODES)}, never a mode that lets it write")
        return args.permission_mode or "default"
    if args.permission_mode is not None:
        if engine_grants and any(e.get("mode") == "write" for e in engine_grants):
            print(
                f"spawn-specialist: warning: --permission-mode {args.permission_mode!r} "
                "overrides the acceptEdits a write engine grant would otherwise force -- "
                "that grant's write access will not materialize under this mode",
                file=sys.stderr,
            )
        return args.permission_mode
    if args.kind in _ACCEPT_EDITS_TRUSTED_KINDS:
        return "acceptEdits"
    if write_grant_forces_accept_edits(args.kind, engine_grants):
        return "acceptEdits"
    return "default"


def _build_extraction(result_text: str, kind: str) -> "marker_extract.Extraction | None":
    """The call site's guard, factored out so a test can drive it directly
    without invoking main()'s subprocess plumbing. The shared implementation
    (``marker_extract.build_extraction``) runs the pass unconditionally
    whenever it can, not only after the legacy any-line regex scan failed."""
    return marker_extract.build_extraction(
        result_text, kind=kind, allowed=markers_for_kind(kind)
    )


# The CHILD's own terminal condition, distinct from every marker/extraction
# outcome above: these two classes mean the child never got far enough to
# answer at all, so asking the marker question about its output is asking the
# wrong question (issue #78, #80 — see CHILD_OUTCOME_NOTE below). CHILD_ANSWERED
# is not a signature match; it is what a genuine terminal marker forces
# regardless of any match (see _resolve_child_outcome's precedence rule).
CHILD_ANSWERED = "CHILD_ANSWERED"
CHILD_INFRA_FAILURE = "CHILD_INFRA_FAILURE"
CHILD_EXHAUSTED = "CHILD_EXHAUSTED"

# Who authored the marker the spawn-cost ledger records (`return_marker_source`): the child's own
# return marker, one this script synthesized (MALFORMED / a CHILD_* envelope), or none routed.
MARKER_SOURCE_CHILD = "child"
MARKER_SOURCE_ENVELOPE = "envelope"
MARKER_SOURCE_NONE = "none"
# The child's own marker, recovered by one resume of its session (child-noanswer-recovery).
MARKER_SOURCE_RESUME = "resume"

# The harness can inject an autonomous-loop prompt into a `claude -p` child that has already
# returned, re-entering it on ScheduleWakeup. The bare names are removed from the child's context
# (--disallowedTools, CLI reference); CLAUDE_CODE_DISABLE_CRON=1 turns the scheduler off
# (https://code.claude.com/docs/en/scheduled-tasks § Disable scheduled tasks).
LOOP_TOOLS_DENIED = ("ScheduleWakeup", "CronCreate", "CronDelete", "CronList")


def cli_grant_tools(rules: "Sequence[str]") -> "list[str]":
    """Translate settings-form permission rules into the CLI --allowedTools/
    --disallowedTools form the harness actually consults.

    This build (claude 2.1.347) loads `--settings` permissions into the
    'flagSettings' destination but never consults them at permission-check
    time, and `--allowedTools` does not parse the settings colon form
    'Tool(prefix:*)' either -- only bare tool names and the glob form
    'Tool(prefix*)' reach the check (probes 2026-12-15: payload rule via
    --settings denied, same rule via the venue project file
    allowed, 'Bash(name:*)' via --allowedTools denied, 'Bash(name:*)' as a bare
    tool and 'Bash(prefix*)' as a glob both allowed). The colon-to-glob
    translation preserves the match set: settings files matched a plain string
    prefix, and the glob matches the same prefix. Rules without the ':*)'
    suffix (bare tool names, exact commands, Edit path globs) pass through
    unchanged."""
    return [rule[:-3] + "*)" if rule.endswith(":*)") else rule for rule in rules]

# Signatures the `claude` CLI itself emits on its own stdout/stderr when a run
# never reaches (or loses) the API, or is refused outright for size before it
# can answer. These are STRUCTURAL strings a host CLI emits about its own
# process, not free text a model authored, so matching them here is parsing a
# machine's own output rather than classifying meaning (the exception this
# repo's regex-not-for-semantic-classification rule carves out) — and the
# match only ever shapes a RECOMMENDATION (see _resolve_child_outcome), never
# suppresses a result the child produced. One entry per family; each cites the
# observed instance that put it here. Additive: an unmatched failure falls
# back to today's NO_MARKER/EXTRACTOR_* handling, never to a guess.
_CHILD_OUTCOME_SIGNATURES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Issue #78, 2026-08-13 dispatch: died on
    # "API Error: Unable to connect to API (ENOTFOUND)" after 24.7 minutes and
    # $0.68 — the child never reached a model turn.
    (CHILD_INFRA_FAILURE, ("API Error", "Unable to connect to API", "ENOTFOUND")),
    # Issue #80, 2026-08-16 dispatch: ran 28.4 minutes and $5.52 and was
    # refused outright with "Prompt is too long", nothing committed.
    (CHILD_EXHAUSTED, ("Prompt is too long",)),
)

# The `claude` CLI's own result text when the account usage limit stops a run, e.g.
# "You've hit your 5-hour limit · resets 4am (Europe/Moscow)" (`is_error: true`, error
# `rate_limit`; 2.1.322, seen on marker-less spawn-cost rows 2026-10-13..11-11). Matched only
# with child-noanswer-recovery on, mapping the run to CHILD_INFRA_FAILURE's retry, not MALFORMED.
_USAGE_LIMIT_SIGNATURES: tuple[str, ...] = (
    "hit your session limit",
    "hit your 5-hour limit",
    "hit your weekly limit",
    "hit your limit",
    "Usage limit reached",
)


def _child_outcome_signatures(usage_limit: bool) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not usage_limit:
        return _CHILD_OUTCOME_SIGNATURES
    return _CHILD_OUTCOME_SIGNATURES + ((CHILD_INFRA_FAILURE, _USAGE_LIMIT_SIGNATURES),)

# The one question a resumed child is asked when its run ended with no return marker.
RESUME_FOR_MARKER_PROMPT = (
    "Your last turn ended without a return marker. Reply only with your return marker line "
    "and its body for the work already done; do no further work."
)
RESUME_TIMEOUT_S = 300
RESUME_BUDGET_USD = "1.0"

CHILD_OUTCOME_NOTE: dict[str, str] = {
    CHILD_INFRA_FAILURE: (
        "the child spawn never reached, or lost, the API before exiting — a "
        "transient infrastructure condition, not a judgement about the "
        "specialist's output. Recommended move: retry the same dispatch."
    ),
    CHILD_EXHAUSTED: (
        "the child spawn was refused for size (a context/prompt-size limit) "
        "before it could answer — a resource condition, not a judgement about "
        "the specialist's output. Recommended move: a reduced brief, or the "
        "re-attest path for a stage the child may have partly completed."
    ),
}


def classify_child_outcome(
    stdout: str, stderr: str, returncode: int, usage_limit: bool = False
) -> tuple[str, str | None]:
    """The high-recall signature scan alone, with no knowledge of whether a
    marker was found — ``returncode`` is accepted for a future signature
    keyed on exit code but unused today; every current signature is a
    substring of the CLI's own stdout/stderr. Returns
    ``(CHILD_INFRA_FAILURE | CHILD_EXHAUSTED, matched_substring)`` or
    ``(CHILD_ANSWERED, None)`` when nothing matches. Callers that need the
    marker-precedence rule applied use ``_resolve_child_outcome`` instead —
    this function alone does NOT know a marker exists and must never be
    treated as the final verdict. ``usage_limit`` adds the usage-limit family
    (child-noanswer-recovery)."""
    haystack = f"{stdout}\n{stderr}"
    for outcome, signatures in _child_outcome_signatures(usage_limit):
        for signature in signatures:
            if signature in haystack:
                return outcome, signature
    return CHILD_ANSWERED, None


def _resolve_child_outcome(
    stdout: str, stderr: str, returncode: int, marker: str | None, usage_limit: bool = False
) -> tuple[str, str | None]:
    """Apply the precedence rule the prefilter's legitimacy rests on: a
    genuine terminal marker ALWAYS outranks a signature match. ``marker`` is
    ``check_planner_return``'s parsed marker (``None`` when no line carried
    one) — the same signal that already decided whether the specialist's
    output was routable. A signature can therefore only relabel a run that
    was already going to MALFORMED/NO_MARKER; it can never discard or
    override a result the child produced."""
    if marker is not None:
        return CHILD_ANSWERED, None
    return classify_child_outcome(stdout, stderr, returncode, usage_limit=usage_limit)


class ResumeOutcome(NamedTuple):
    result_text: str
    returncode: int | None
    duration_ms: int
    cost_usd: float | None


def resumable_session(payload: object) -> "str | None":
    """The session a marker-less child may be resumed under: only the `session_id` of its own
    result payload, and only when that payload is not an error. Never the transcript-stem id
    `resolve_child_session_id` falls back to -- in a workdir shared with a sibling child that
    stem can name the sibling's session."""
    if not isinstance(payload, dict) or payload.get("is_error"):
        return None
    sid = payload.get("session_id")
    return sid if isinstance(sid, str) and sid else None


def _resume_for_marker(
    child_session_id: str, env: Mapping[str, str], cwd: "Path | str", model: str,
    carried_args: Sequence[str] = (),
    timeout_s: float = RESUME_TIMEOUT_S, budget_usd: str = RESUME_BUDGET_USD,
    opencode_cmd: "Sequence[str] | None" = None,
    limit: opencode_cost.SpendLimit | None = None,
) -> ResumeOutcome:
    """Resume a marker-less child once and ask it only for its return marker.

    ``carried_args`` are the original child's settings, system prompt, permission mode,
    added directories and effort, so the resumed turn runs under the same surface.
    Launched supervised like the child itself; a run past ``timeout_s`` is torn down and
    returns empty text, which leaves the caller on today's MALFORMED path."""
    cmd = list(opencode_cmd) if opencode_cmd is not None else [
        "claude", "-p", "--resume", child_session_id,
        "--output-format", "json",
        "--max-budget-usd", budget_usd,
        "--disallowedTools", ",".join(LOOP_TOOLS_DENIED),
        "--model", model,
        *carried_args,
    ]
    started = time.monotonic()
    proc = proc_tree.launch_supervised(
        cmd, env=dict(env), cwd=cwd, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    stdout = ""
    try:
        if limit is None:
            stdout, _ = proc.communicate(input=RESUME_FOR_MARKER_PROMPT, timeout=timeout_s)
        else:
            stdout, _, _, _ = communicate_until_final_result(
                proc, RESUME_FOR_MARKER_PROMPT, 0, limit=limit, timeout_s=timeout_s,
            )
    except subprocess.TimeoutExpired:
        pass
    finally:
        proc_tree.kill_tree(proc)
    duration_ms = int((time.monotonic() - started) * 1000)
    payload = opencode_spawn.payload_from_events(stdout) if opencode_cmd is not None else _load_json_payload(stdout)
    text, cost = "", None
    if isinstance(payload, dict):
        text = payload.get("result") or ""
        cost = payload.get("cost_usd") or payload.get("total_cost_usd")
    if limit is not None:
        cost = opencode_cost.call_usage(stdout, home=opencode_cost.data_home(env)).cost
        limit.reconcile(cost)
    return ResumeOutcome(text, proc.returncode, duration_ms, cost)


def _child_outcome_envelope(outcome: str, matched: str, result_text: str, stderr: str) -> str:
    """The envelope for a CHILD_INFRA_FAILURE / CHILD_EXHAUSTED run: states
    what happened to the RUN, never that the output was malformed. Falls back
    to stderr for the preserved body when the child's stdout never carried
    anything (the common shape for both documented instances)."""
    body = result_text if result_text.strip() else stderr
    return f"{outcome}: {CHILD_OUTCOME_NOTE[outcome]} (matched {matched!r}).\n\n{body}"


_USAGE_LIMIT_RESET = re.compile(r"resets\s+([^\n\"]+)")


def _usage_limit_envelope(matched: str, result_text: str, stderr: str) -> str:
    """CHILD_INFRA_FAILURE (so the parent still gets retry_dispatch) with reason=account_limit:
    an immediate retry would hit the same limit, so the note says to wait for the reset."""
    body = result_text if result_text.strip() else stderr
    reset = _USAGE_LIMIT_RESET.search(f"{result_text}\n{stderr}")
    reset_note = f" (resets {reset.group(1).strip()})" if reset else ""
    return (
        f"{CHILD_INFRA_FAILURE}: reason=account_limit — the account usage limit stopped the "
        f"child{reset_note}. Recommended move: retry the same dispatch only after the limit "
        "resets, not immediately. The child may have partly modified the working tree before "
        f"it stopped; check it before the retry (matched {matched!r}).\n\n{body}"
    )


def main(argv: list[str] | None = None) -> int:
    return _main(argv, prompt_only=False)


def assembled_prompt(argv: list[str]) -> str:
    """The prompt `main(argv)` would send, in full whatever its length: nothing is
    spawned, no handoff record is written and the size ceiling is not applied. Under OpenCode
    it is the brief without the SKILL text that heads the child's user turn, which is
    prepended after this return. Raises
    ValueError when `main(argv)` would refuse before it had a prompt."""
    result = _main(argv, prompt_only=True)
    if not isinstance(result, str):
        raise ValueError(f"spawn-specialist refused these arguments (exit {result}) before assembling a prompt")
    return result


def _main(argv: list[str] | None, prompt_only: bool) -> "int | str":
    args = build_parser().parse_args(argv)
    if not args.handoff_preview:
        return _launch(args, prompt_only)
    args.dry_run = True
    token = _INSPECTING.set(True)
    try:
        return _launch(args, prompt_only)
    finally:
        _INSPECTING.reset(token)


def _launch(args, prompt_only: bool) -> "int | str":

    bound_host = os.environ.get("AGENTCTL_RUNTIME_HOST")
    if bound_host == "cursor":
        print(
            "error: AGENTCTL_RUNTIME_HOST=cursor; refusing to spawn a Claude "
            "`claude -p` specialist from a Cursor-bound session. Use "
            "spawn-cursor-specialist.py instead.",
            file=sys.stderr,
        )
        log_refused("cross-host", {"kind": args.kind, "bound_host": bound_host, "this_host": "claude"})
        return 5

    if not argv_text.is_readable_file(args.plan):
        print(argv_text.file_arg_error("--plan", args.plan), file=sys.stderr)
        log_refused("plan-not-found", {"kind": args.kind, "plan": argv_text.abbreviate(args.plan)})
        return 2
    skill = None if is_manager_kind(args.kind) else skill_path(args.kind)
    if skill is not None and not skill.exists():
        print(f"error: unknown specialization (no SKILL.md at {skill})", file=sys.stderr)
        log_refused("unknown-kind", {"kind": args.kind})
        return 2

    if args.project_settings is not None and tuple(args.project_settings.parts[-2:]) != (".claude", "settings.local.json"):
        print(
            f"error: --project-settings must be a path ending in .claude/settings.local.json, "
            f"got {args.project_settings} — refusing to merge an arbitrary file's permissions "
            f"into this child's --settings grant",
            file=sys.stderr,
        )
        log_refused("project-settings-path-shape", {"kind": args.kind})
        return 2

    constants = parse_config_md()
    depth_now = max(
        int(os.environ.get("AGENT_RECURSION_DEPTH", "0")),
        session_recursion_depth(args.session, args.state_root),
    )
    depth_next = depth_now + 1
    cap = recursion_max(constants)
    if depth_next > cap:
        print(
            f"error: spawn would push AGENT_RECURSION_DEPTH to {depth_next}, "
            f"above max-recursion-depth={cap}. Stop and escalate to the user "
            f"per CLAUDE.md § Recursion cap (hard).",
            file=sys.stderr,
        )
        log_refused("recursion-cap", {"kind": args.kind, "depth_attempted": depth_next, "cap": cap})
        return 3

    linked = (
        _linked_session(args.session, args.state_root, depth_now)
        if args.session is not None and args.stage_index is not None
        else None
    )
    if linked is not None:
        ancestor = norm_loop_ancestor(linked, args.stage_index)
        if ancestor is not None:
            print(
                f"LOOP_DETECTED: stage {args.stage_index} of session {args.session} carries the "
                f"norm already delegated at stage {ancestor.get('stage_index')} of session "
                f"{ancestor.get('session')} (norm_digest {ancestor.get('norm_digest')}); "
                "re-delegating it would loop. Edit the norm or escalate."
            )
            log_refused(
                "norm-loop",
                {"kind": args.kind, "stage_index": args.stage_index, "matching": ancestor, "depth": depth_next},
            )
            return EXIT_NORM_LOOP

    # A developer spawn's static prefix (skill body + context dossier) alone burns
    # ~$1 in cache reads before the first edit, so budget-small ($1) is exhausted
    # mid-flight (error_max_budget_usd) even on a trivial fix. Floor developer at
    # medium. See experience leaf 2026-06-24-developer-marker-not-on-line-1-false-block.
    if args.kind == "developer" and args.budget == "small":
        print(
            "notice: kind=developer with --budget small is structurally insufficient "
            "(static prefix alone ~$1); bumping to medium.",
            file=sys.stderr,
        )
        args.budget = "medium"

    # Tiers are telemetry labels. Callers with a spending limit can tighten the global ceiling.
    tier_label_usd = budget_value(args.budget, constants)
    cap = runaway_ceiling(constants)
    if args.max_budget_usd is not None and args.max_budget_usd < float(cap):
        cap = str(args.max_budget_usd)

    if args.workdir is not None and not args.workdir.is_dir():
        print(f"error: --workdir does not exist or is not a directory: {args.workdir}", file=sys.stderr)
        log_refused("workdir-not-found", {"kind": args.kind, "workdir": str(args.workdir)})
        return 2
    workdir = str(args.workdir) if args.workdir is not None else os.getcwd()
    under_opencode = args.runtime_host == HOST_OPENCODE or (
        args.runtime_host is None and host_llm.bound_host() == HOST_OPENCODE
    )
    opencode_model: "str | None" = None
    stamp_environ: "Mapping[str, str]" = os.environ
    if under_opencode:
        stamp_environ = {**os.environ, "AGENTCTL_RUNTIME_HOST": HOST_OPENCODE}
        if not prompt_only:
            os.environ["AGENTCTL_RUNTIME_HOST"] = HOST_OPENCODE
        opencode_model = opencode_spawn.resolve_model(
            args.model,
            _clamp_complexity(args.complexity, args.max_complexity) if args.complexity else None,
        )
    if not prompt_only:
        redirected = opencode_config_root_refusal() if under_opencode else config_root_refusal()
        if redirected is not None:
            print(f"error: refusing to spawn: {redirected}", file=sys.stderr)
            if under_opencode:
                log_opencode_refusal(args, opencode_spawn.Refusal("config-root", redirected), stamp_environ)
            else:
                log_refused("config-root-redirected", {"kind": args.kind, "reason": redirected})
            return 2
    if not prompt_only and not args.dry_run and under_opencode:
        opencode_refusal = opencode_spawn.preflight(opencode_model)
        if opencode_refusal is not None:
            print(f"error: refusing to spawn under OpenCode ({opencode_refusal.code}): {opencode_refusal.detail}; "
                  "no Claude child is started in its place", file=sys.stderr)
            log_opencode_refusal(args, opencode_refusal, stamp_environ)
            return 4
    venue_settings, not_venue = dispatched_venue(workdir, args.session, args.state_root)
    refusal = (
        project_settings_refusal(args.project_settings, venue_settings, not_venue)
        if args.project_settings is not None else None
    )
    if refusal is not None:
        print(
            f"error: --project-settings {args.project_settings} refused: {refusal} — refusing to "
            f"merge its permissions into this child's --settings grant",
            file=sys.stderr,
        )
        log_refused("project-settings-not-dispatched", {"kind": args.kind, "workdir": workdir, "session": args.session})
        return 2
    user_only = user_only_reason(workdir, not_venue, os.environ.get("CLAUDE_CODE_SESSION_ID"))
    setting_sources = SETTING_SOURCES_WITH_PROJECT if user_only is None else SETTING_SOURCES_USER_ONLY
    child_project_override = None
    if not prompt_only:
        if user_only is not None and project_settings_sources(workdir)[0]:
            print(
                f"notice: the child loads user settings only (--setting-sources {setting_sources}), "
                f"not the project settings of {workdir}: {user_only}",
                file=sys.stderr,
            )
        stop, child_project_override = _child_project_gate(args, workdir, user_only)
        if stop is not None:
            return stop
    guard_exempt_paths: list[str] = []
    for exempt in args.guard_exempt or ():
        if ".." in exempt.parts:
            print(f"error: --guard-exempt {exempt} has a '..' segment — refused", file=sys.stderr)
            log_refused("guard-exempt-path-shape", {"kind": args.kind})
            return 2
        guard_exempt_paths.append(os.path.normpath(Path(workdir) / exempt))

    plans_directory = plans_dir()

    # --review-topo replaces the whole-plan/--plan-brief projection outright:
    # topo_pair stays None for every ordinary spawn (the overwhelming majority),
    # in which case every block below that checks it is a no-op and behavior is
    # unchanged from before this flag existed.
    topo_pair: "str | None" = None
    topo_plan_sha256: "str | None" = None
    topo_doc = None
    topo_history: "dict | None" = None
    topo_check_scripts: list[Path] = []
    topo_check_dirs: list[Path] = []
    if args.review_topo_history is not None and args.review_topo is None:
        print("error: --review-topo-history is only valid with --review-topo.", file=sys.stderr)
        log_refused("review-topo-history-without-review-topo", {"kind": args.kind})
        return 2
    if args.agreed_understanding is not None and args.review_topo is None:
        print("error: --agreed-understanding is only valid with --review-topo.", file=sys.stderr)
        log_refused("agreed-understanding-without-review-topo", {"kind": args.kind})
        return 2
    if args.plan_review and args.kind != "thinker":
        print("error: --plan-review is only valid with --kind thinker.", file=sys.stderr)
        log_refused("plan-review-wrong-kind", {"kind": args.kind})
        return 2
    if args.review_topo is not None:
        if args.kind != "thinker":
            print(
                "error: --review-topo is only valid with --kind thinker (the "
                "rely-guarantee review protocol it materializes is a thinker "
                "return shape).",
                file=sys.stderr,
            )
            log_refused("review-topo-wrong-kind", {"kind": args.kind, "review_pair": args.review_topo})
            return 2
        if args.stage_index is not None:
            print(
                "error: --review-topo replaces the whole-plan/--stage-index "
                "projection outright -- it cannot be combined with "
                "--stage-index.",
                file=sys.stderr,
            )
            log_refused("review-topo-conflict", {"kind": args.kind, "review_pair": args.review_topo})
            return 2
        try:
            topo_pair = parse_review_topo_pair(args.review_topo)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            log_refused("review-topo-bad-pair", {"kind": args.kind, "review_pair": args.review_topo})
            return 2
        try:
            topo_doc, topo_plan_sha256 = load_review_doc(str(args.plan))
        except PlanError as exc:
            print(f"error: --review-topo: {exc}", file=sys.stderr)
            log_refused("review-topo-plan-error", {"kind": args.kind, "review_pair": topo_pair})
            return 2
        try:
            if is_unit_id(topo_pair):
                parse_unit(topo_doc, topo_pair)
            else:
                parse_pair(topo_doc, topo_pair)
        except ValueError as exc:
            print(f"error: --review-topo {topo_pair}: {exc}", file=sys.stderr)
            log_refused(
                "review-topo-unknown-pair",
                {"kind": args.kind, "review_pair": topo_pair, "plan_sha256": topo_plan_sha256},
            )
            return 2
        if args.review_topo_history is not None:
            try:
                topo_history = json.loads(Path(args.review_topo_history).read_text(encoding="utf-8"))
                if not (isinstance(topo_history, dict) and isinstance(topo_history.get("records"), list)
                        and isinstance(topo_history.get("changed_parts_since_last"), list)):
                    raise ValueError("expected an object with `records` and `changed_parts_since_last` lists")
            except (OSError, ValueError) as exc:
                print(f"error: --review-topo-history {args.review_topo_history}: {exc}", file=sys.stderr)
                log_refused("review-topo-history-unreadable", {"kind": args.kind, "review_pair": topo_pair})
                return 2
        topo_check_scripts = review_check_scripts(topo_doc, Path(args.plan))
        topo_check_dirs = review_check_script_dirs(topo_check_scripts)

    # The plan content of this spawn's prompt, built once. --dry-run must write nothing,
    # so it computes the view path and prints the intended TOPO-VIEW line below.
    site: "SitePrompt | None" = None
    try:
        site = plan_site(
            args, view_root=args.view_root, history=topo_history, materialize=not args.dry_run,
        )
    except (TopoUnitsCorrupt, PlanError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        log_refused(
            "review-topo-materialize-failed" if topo_pair is not None else "stage-brief-error",
            {"kind": args.kind, "review_pair": topo_pair, "plan_sha256": topo_plan_sha256,
             "stage_index": args.stage_index},
        )
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        log_refused(
            "stage-brief-error",
            {"kind": args.kind, "plan": argv_text.abbreviate(args.plan), "stage_index": args.stage_index},
        )
        return 2

    # engine_grants stays None unless BOTH --session and --stage-index are given
    # AND the engine's own executor field for that stage matches --kind (checked
    # inside load_engine_stage_grants) -- a mismatch or unknown session falls
    # back to kind-baseline-only settings rather than failing the spawn.
    engine_grants: "list[dict] | None" = None
    # evidence_dir stays None for the same conditions as engine_grants, plus a
    # kind gate applied inside load_or_create_evidence_dir itself: only a
    # kind=="developer" spawn gets an evidence directory. It is never folded
    # into engine_grants -- see load_or_create_evidence_dir and
    # build_child_settings's evidence_dir parameter -- so it cannot move an
    # already-approved plan's grants_sha256 (computed purely from the
    # PlanDoc's own declared/derived grants).
    evidence_dir: "str | None" = None
    # A review kind is never the stage's executor, so engine_grants is None for it; what it
    # reviews lies in the directories the stage's grants name, which it reads from here, as read
    # only. Held apart from engine_grants so that no reader of those (the handoff record's
    # resources, the grant-widening check, the permission mode, the write guards) sees a grant.
    review_read_dirs: list[str] = []
    if args.session is not None and args.stage_index is not None:
        engine_grants = load_engine_stage_grants(
            args.session, args.stage_index, args.kind, state_root=args.state_root
        )
        if args.planning_only:
            engine_grants = planning_only.grants(engine_grants)
        if linked is not None:
            uncovered = uncovered_grants(linked, args.stage_index, engine_grants or [])
            if uncovered:
                print(grant_widening_refusal(linked, args.stage_index, args.kind, uncovered), end="")
                log_refused(
                    "grant-widening",
                    {
                        "kind": args.kind,
                        "stage_index": args.stage_index,
                        "uncovered": [_grant_text(e) for e in uncovered],
                    },
                )
                return EXIT_GRANT_WIDENING
        if topo_pair is None:
            review_read_dirs = load_review_read_dirs(
                args.session, args.stage_index, args.kind, state_root=args.state_root
            )
        from agentctl import cli as agentctl_cli

        try:
            if args.handoff_preview:
                if args.kind == "developer":
                    evidence_dir = str(agentctl_cli.evidence_dir_for(args.session, args.stage_index))
            else:
                evidence_dir = load_or_create_evidence_dir(args.session, args.stage_index, args.kind)
        except agentctl_cli.EvidenceDirError as exc:
            print(f"error: {exc}", file=sys.stderr)
            log_refused("evidence-dir-refused", {"kind": args.kind, "stage_index": args.stage_index})
            return 2

    permission_mode = resolve_permission_mode(args, engine_grants)

    # A spawn is linked when the engine can name the stage it works for: the child then
    # gets a norm handoff and a pre-assigned session id its own-contour channel is pinned
    # to. The record is only decided here and written once the brief assembles, so the
    # brief, the argv, the settings and the env all see one decision. The kill switch
    # (ADR-0010 § Amendment) turns it off; off is the same unlinked path a failed record takes.
    handoff_record: "dict | None" = None
    handoff_store = None
    hand_subplan = False
    names_a_stage = bool(args.session) and args.stage_index is not None
    if names_a_stage and not agentctl_config.child_contour_linking_enabled(constants=constants):
        print(
            f"note: child-contour linking is off ({CHILD_CONTOUR_LINKING_KEY} in config.md, "
            f"override {CHILD_CONTOUR_LINKING_ENV}=1), spawning unlinked",
            file=sys.stderr,
        )
    elif names_a_stage:
        from agentctl.store import FileStateStore

        handoff_store = FileStateStore(args.state_root) if args.state_root is not None else FileStateStore()
        hand_subplan = hands_approved_subplan(
            args.kind, bool(getattr(args, "planning_only", False)), executor_of_stage(handoff_store, args.session, args.stage_index))
        try:
            handoff_record = norm_handoff_record(
                args.session, args.stage_index, args.kind, depth_next, engine_grants,
                store=handoff_store, workdir=workdir, permission_mode=permission_mode,
                hand_subplan=hand_subplan,
            )
        except Exception as exc:
            print(f"warning: norm handoff unavailable, spawning unlinked: {exc}", file=sys.stderr)
    child_linked = handoff_record is not None
    if child_linked and args.kind not in REVIEW_KINDS:
        stage_executor = executor_of_stage(handoff_store, args.session, args.stage_index)
        if stage_executor is not None and stage_executor != f"spawn:{args.kind}":
            print(
                f"error: stage {args.stage_index} of session {args.session} is executed by "
                f"`{stage_executor}`, not `spawn:{args.kind}`: a linked `{args.kind}` spawn would get "
                "an empty grant set and fail on every rule outside the handoff. Fix the stage's "
                "executor or spawn the kind it names.",
                file=sys.stderr,
            )
            log_refused(
                "executor-kind-mismatch",
                {"kind": args.kind, "stage_index": args.stage_index, "executor": stage_executor},
            )
            return 2
    # A re-dispatch of the stage continues the previous child's engine session, so what
    # the root recorded on it between the two spawns reaches the child.
    resumed = (
        resumable_child_session(
            handoff_store, args.session, args.stage_index, workdir, handoff_record["norm_digest"],
        )
        if child_linked else None
    )
    resumed_transcript: "Path | None" = None
    resumed_state = None
    # The one decision (norm_handoff.session_choice; the table is in the README's Resume
    # paragraph). With a block in the record, a found session is resumed only where it starts on
    # that block; any other, the executor's own earlier plan-path session and a consult's or a
    # planning-only spawn's included, is left linked as it was and a fresh session takes the
    # stage's child record. Without a block it is resumed, except that a spawn that is not the
    # executor's work never takes the record from a session that started. A review is always a
    # fresh session that leaves the record as it is. The renewal of a held block below runs
    # after the choice and does not read it.
    choice = norm_handoff.session_choice(
        handoff_record, resumed[2] if resumed is not None else None, found=resumed is not None,
        is_executor_work=hand_subplan, is_review=args.kind in REVIEW_KINDS,
        recorded_kind=resumed[3] if resumed is not None else None)
    leaves_started_child = choice == norm_handoff.FRESH_LEAVING
    if choice != norm_handoff.RESUME:
        resumed = None
    if resumed is not None:
        own_session, resumed_transcript, resumed_state, _ = resumed
        keep_held_block_when_parent_unreadable(
            handoff_record, resumed_state, args.session, args.stage_index, handoff_store,
            hand_subplan=hand_subplan)
    else:
        own_session = str(uuid.uuid4()) if child_linked else None
    child_starts = child_linked and norm_handoff.child_starts_approved(handoff_record, resumed_state)

    add_dir_argv: list[str] = []
    if topo_pair is not None:
        # --review-topo withholds the plans-directory grant entirely -- the
        # child gets only its one-pair view directory below (none for a unit),
        # never the whole plans_dir() a whole-plan thinker spawn would carry.
        for view_dir in site.add_dirs:
            add_dir_argv.extend(["--add-dir", view_dir])
        for check_dir in topo_check_dirs:
            add_dir_argv.extend(["--add-dir", str(check_dir)])
    else:
        add_dir_argv.extend(plans_add_dir_args(args.kind, plans_directory))
        for view_dir in site.add_dirs:
            add_dir_argv.extend(["--add-dir", view_dir])
    add_dir_argv.extend(repo_root_add_dir_args(args.kind, workdir))
    for review_dir in review_read_dirs:
        add_dir_argv.extend(["--add-dir", review_dir])
    grant_add_dir_argv: list[str] = []
    if engine_grants:
        grant_add_dir_argv.extend(stage_grant_add_dir_args(engine_grants))
    if evidence_dir:
        grant_add_dir_argv.extend(stage_grant_add_dir_args([{"path": evidence_dir, "mode": "write"}]))
    own_plan_dir = own_plan_path(own_session).parent if child_linked else None
    own_plan_add_dir_argv = ["--add-dir", str(own_plan_dir)] if own_plan_dir is not None else []
    head_add_dir_argv = add_dir_argv
    add_dir_argv = head_add_dir_argv + own_plan_add_dir_argv + grant_add_dir_argv
    add_dir_paths = _paths_from_add_dir_argv(add_dir_argv)

    perms = permissions_digest(args.project_permissions)
    topo_bundle: "str | None" = None
    if topo_pair is not None:
        topo_bundle = site.text
        if topo_check_scripts:
            topo_bundle += "\n\n" + check_scripts_brief_section(topo_check_scripts)
    push_rules = push_allow_rules(linked, args.stage_index, args.kind)

    series_input = ""
    if args.round_receipt:
        from agentctl import pr_round
        from agentctl.store import FileStateStore
        parent = FileStateStore(args.state_root).load(args.session) if args.session else None
        current = parent.active_stage() if parent else None
        if not (current and current.index == args.stage_index and current.spawn_kind() == args.kind
                and pr_round.bound(parent, current, args.round_receipt)):
            print("error: stale review round or wrong stage", file=sys.stderr)
            log_refused("round-mismatch", {"kind": args.kind, "stage_index": args.stage_index})
            return 2
        series_input = pr_round.brief(parent, current)
    checkpoint = None
    resume_note = ""
    if resumed_state is not None:
        from agentctl import handoff
        handoff_mode = handoff.preflight_mode()
        if args.handoff_preview or handoff_mode == "1":
            checkpoint = handoff.checkpoint(resumed_state, handoff_record, _session_plan(resumed_state))
            if handoff_mode == "1":
                resume_note = handoff.checkpoint_text(checkpoint)

    def brief(own_contour: bool, started: bool = False) -> str:
        return assemble_prompt(
            args,
            depth_next,
            perms,
            workdir=workdir,
            permission_mode=permission_mode,
            add_dir_paths=add_dir_paths,
            stage_grant_entries=engine_grants,
            evidence_dir=evidence_dir,
            topo_bundle=topo_bundle,
            site=site,
            own_contour=own_contour,
            own_plan=own_plan_path(own_session) if own_contour else None,
            push_rules=push_rules,
            started=own_contour and started,
        ) + series_input + (resume_note if own_contour else "")

    try:
        prompt = brief(child_linked, child_starts)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        log_refused(
            "stage-brief-error",
            {"kind": args.kind, "plan": argv_text.abbreviate(args.plan), "stage_index": args.stage_index},
        )
        return 2
    if prompt_only:
        return prompt

    # The plan view directory the prompt names and, for --review-topo (whose
    # plans-directory grant was withheld above), the directories of the plan's check
    # scripts: Read allow + Edit deny, the same directional pair plans_permission_rules
    # uses for its own read kinds.
    read_dirs = [Path(d) for d in site.add_dirs] + topo_check_dirs + [Path(d) for d in review_read_dirs]

    def settings_for(linked: bool) -> "dict | None":
        """The child's `--settings` payload, or None after a refusal was logged. Built
        before the handoff record is written: the record carries its `permissions.allow`."""
        try:
            return child_permission_settings(
                args.kind,
                None if topo_pair is not None else plans_directory,
                args.project_settings,
                engine_grants,
                workdir=workdir,
                evidence_dir=evidence_dir,
                guard_exempt_paths=guard_exempt_paths,
                read_dirs=read_dirs,
                own_session=own_session if linked else None,
                push_rules=push_rules,
            )
        except GrantShadowError as exc:
            print(f"error: {exc}", file=sys.stderr)
            log_refused("grant-shadowed", {"kind": args.kind, "stage_index": args.stage_index})
            return None

    child_settings = settings_for(child_linked)
    if child_settings is None:
        return 2
    opencode_plan = None
    if under_opencode:
        opencode_plan = opencode_permission_plan(child_settings, permission_mode, workdir, add_dir_paths)
        if refuse_unmapped(args, opencode_plan, stamp_environ):
            return 4
    if handoff_record is not None:
        attach_child_permission_surface(handoff_record, child_settings, add_dir_paths)
    handoff_env_value: "str | None" = None
    norm_fixed = (
        resumed is not None and resumed_state is not None and resumed_state.parent_link is not None
        and resumed_state.parent_link.get("norm_digest") != handoff_record["norm_digest"]
    )
    # A resume under the same norm also gets a fresh record: the adopted one was written for
    # an earlier spawn and may carry other settings than this child is started with.
    if handoff_record is not None and not args.dry_run:
        # Written only now: a brief that cannot be assembled leaves no record behind. A
        # record that cannot be written makes the spawn unlinked -- brief included.
        try:
            path, sha = norm_handoff.write_record(handoff_store.root, handoff_record)
            handoff_env_value = norm_handoff.format_env_value(path, sha)
            if resumed_state is not None and resumed_state.parent_link is not None:
                refresh_resumed_child_link(
                    handoff_store, resumed_state, handoff_env_value,
                    keep_approval=not norm_fixed and (
                        not norm_handoff.started_approved(resumed_state) or child_starts),
                )
        except Exception as exc:
            print(f"warning: norm handoff not written, spawning unlinked: {exc}", file=sys.stderr)
            handoff_record, child_linked, own_session, resumed_transcript = None, False, None, None
            handoff_env_value, own_plan_dir = None, None
            add_dir_argv = head_add_dir_argv + grant_add_dir_argv
            add_dir_paths = _paths_from_add_dir_argv(add_dir_argv)
            prompt = brief(False)
            child_settings = settings_for(False)
            if child_settings is None:
                return 2
            if under_opencode:
                opencode_plan = opencode_permission_plan(child_settings, permission_mode, workdir, add_dir_paths)
                if refuse_unmapped(args, opencode_plan, stamp_environ):
                    return 4
    if child_linked and not args.dry_run:
        # A spawn that leaves the stage's record (a review, a consult) still needs its own
        # session named for the engine to adopt its handoff; it gets a record of its own.
        write_record = (norm_handoff.write_leaving_session if leaves_started_child
                        else norm_handoff.write_child_session)
        try:
            write_record(
                handoff_store.root, args.session, args.stage_index,
                session=own_session, workdir=workdir, kind=args.kind,
            )
        except Exception as exc:
            print(f"warning: child-session record not written, a re-dispatch will start a "
                  f"fresh session: {exc}", file=sys.stderr)
    model = (opencode_model or "<provider>/<model>") if under_opencode else resolve_model(args)
    if under_opencode and skill is not None:
        # An OpenCode agent definition's prompt key has no probe evidence on the pin, so the composed
        # SKILL.md and marker protocol head the user turn, and the size ceiling counts them.
        prompt = f"{composed_system_prompt_text(skill)}\n\n---\n\n{prompt}"

    ceiling_chars = dispatch_prompt_ceiling_chars(model)
    if prompt_exceeds_ceiling(prompt, model):
        measured = len(prompt)
        print(
            f"error: assembled prompt is {measured} chars, exceeding the "
            f"{ceiling_chars}-char ({dispatch_prompt_ceiling_tokens(model)}-token) "
            f"pre-spawn refusal ceiling for this child (resolved to --model {model}); "
            f"refusing before spawning. Shrink constraints/dossier, dispatch with "
            f"--plan-brief if not already set, or split the review itself via "
            f"--review-topo <pair> (materializes one base-service pair review "
            f"at a time; scripts/plan-review-topological.py is the planned "
            f"whole-plan driver that walks every pair through it). If none of "
            f"that brings it under the ceiling, a user-authored override -- "
            f"dispatching this child by hand, outside this refusal -- is the "
            f"remaining exit; this script never raises the ceiling or degrades "
            f"the prompt silently to force a fit.",
            file=sys.stderr,
        )
        log_refused(
            "prompt-too-large",
            {
                "kind": args.kind,
                "chars": measured,
                "ceiling_chars": ceiling_chars,
                "model": model,
                "plan_brief": getattr(args, "plan_brief", False),
                "stage_index": args.stage_index,
                "review_pair": topo_pair,
                "plan_sha256": topo_plan_sha256,
            },
        )
        return 5

    if args.handoff_preview:
        from agentctl import handoff
        from agentctl.store import FileStateStore
        if engine_grants is None:
            print("error: cannot bind the stage, executor and grant set", file=sys.stderr)
            return 2
        parent = FileStateStore(args.state_root).load(args.session)
        try:
            active = parent.stage(args.stage_index) if parent else None
        except KeyError:
            active = None
        if not active or active.spawn_kind() != args.kind:
            return 2
        report = handoff.materialized(
            args, stage=active, model=model, workdir=workdir,
            permission_mode=permission_mode, settings=child_settings, add_dirs=add_dir_paths,
            linked=child_linked, resumed=resumed is not None,
            prompt_chars=len(prompt), ceiling_chars=ceiling_chars, under_opencode=under_opencode)
        if own_plan_dir and not resumed:
            report["add_dirs"] = ["<new child plan>" if p == str(own_plan_dir) else p
                                  for p in report["add_dirs"]]
        report["checkpoint"] = checkpoint
        report["setting_sources"] = setting_sources
        print(json.dumps(report, sort_keys=True))
        return 0

    resource_grant_hook = child_linked and resource_grant_hook_enabled(constants=constants)
    if resource_grant_hook and not under_opencode:
        register_resource_grant_hook(child_settings, resource_grant_hook_timeout_s(constants))

    system_prompt_args = (
        ["--append-system-prompt-file", str(composed_system_prompt_file(skill))]
        if skill is not None and not under_opencode
        else []
    )
    # Pass the child's autocompact window pin via --settings (highest in the
    # settings precedence ladder) so it beats the same key in
    # ~/.claude/settings.json. Setting it in the child's process env does NOT
    # work: settings.json env is applied after process start and wins (see
    # memory-global leaf claude-code-settings-env-precedence.md).
    settings_args = ["--setting-sources", setting_sources, "--settings", json.dumps(child_settings)]
    permission_args = ["--permission-mode", permission_mode] if permission_mode is not None else []
    # The --settings payload above still carries the grants for builds that
    # consult it, but this build does not (see cli_grant_tools): deliver the
    # same allow/deny rules through the CLI channel it does consult, so the
    # stage's grants reach the child's permission checks on every build.
    child_permissions = child_settings.get("permissions") or {}
    cli_allow_args = (
        ["--allowedTools", ",".join(cli_grant_tools(child_permissions.get("allow") or []))]
        if child_permissions.get("allow")
        else []
    )
    cli_deny_flag = ",".join(LOOP_TOOLS_DENIED + tuple(cli_grant_tools(child_permissions.get("deny") or [])))
    cmd = [
        "claude",
        "-p",
        *system_prompt_args,
        "--max-budget-usd",
        cap,
        "--output-format",
        "json",
        *settings_args,
        *cli_allow_args,
        "--disallowedTools",
        cli_deny_flag,
    ]
    cmd.extend(add_dir_argv)
    if resumed_transcript is not None:
        cmd.extend(["--resume", own_session])
    elif own_session is not None:
        # The harness session id becomes this uuid, which is also the id the child's
        # engine autostarts under, so AGENTCTL_OWN_SESSION names that engine session.
        cmd.extend(["--session-id", own_session])
    cmd.extend(permission_args)
    cmd.extend(["--model", model])
    cmd.extend(["--effort", args.effort])
    # A marker-recovery resume (child-noanswer-recovery) runs under the same surface.
    resume_carried_args = [
        *system_prompt_args, *settings_args, *cli_allow_args, *add_dir_argv, *permission_args, "--effort", args.effort,
    ]
    # The prompt is NOT appended to argv: with the plan inlined it exceeds Linux
    # MAX_ARG_STRLEN (32 pages = 131072 bytes for a single argv string), which execve
    # rejects with E2BIG before the child starts. It travels via stdin instead (see
    # the launch below); `claude -p` reads its prompt from stdin.

    opencode_config: "dict | None" = None
    opencode_rows: "list[dict]" = []
    if under_opencode:
        opencode_config = opencode_spawn.child_config(
            args.kind, opencode_plan, opencode_spawn.shim_file(opencode_spawn.oe.child_integration_dir()).parent)
        if resource_grant_hook:
            opencode_rows.append(opencode_spawn.resource_grant_row(
                RESOURCE_GRANT_HOOK_MATCHER, str(Path(SCRIPTS_DIR) / "hook-resource-grant-check.py"),
                resource_grant_hook_timeout_s(constants),
            ))
        if os.environ.get(PATTERNS_MARKER_ROW_ENV):
            opencode_rows.append(opencode_spawn.resource_grant_row(
                PATTERNS_MARKER_ROW_MATCHER, str(Path(SCRIPTS_DIR) / "hook-a8-patterns-marker.py"), 10,
            ))
        cmd = opencode_spawn.launch_argv(args.kind, model)
        resumed_transcript = None

    if args.dry_run:
        if topo_pair is not None and site.view_dir is not None:
            print(f"TOPO-VIEW: {site.view_dir} files={','.join(site.view_files)}")
        elif topo_pair is not None:
            print("TOPO-VIEW: none files=")
        print("=== assembled prompt (delivered via stdin) ===")
        print(prompt)
        print("\n=== command (not executed) ===")
        # The prompt is piped via stdin, so it is not a member of cmd; print cmd
        # verbatim and note the stdin payload size separately.
        print(" ".join(repr(c) if " " in c else c for c in cmd))
        print(f"# stdin: <prompt {len(prompt)} chars>")
        if opencode_config is not None:
            print("\n=== opencode config (not written) ===")
            print(json.dumps(opencode_spawn.redacted_config(opencode_config), sort_keys=True))
            print("\n=== opencode extra hook rows (not written) ===")
            print(opencode_spawn.extra_rows_text(opencode_rows))
        if handoff_record is not None:
            print("\n=== norm handoff record (not written) ===")
            print(json.dumps(handoff_record, sort_keys=True))
        return 0

    if not under_opencode and shutil.which("claude") is None:
        print("error: `claude` not on PATH; cannot spawn. Re-run with --dry-run to inspect the prompt.", file=sys.stderr)
        return 4

    # Created last, past every refusal above, so a refused spawn leaves no empty directory.
    if own_plan_dir is not None:
        try:
            own_plan_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            own_plan_dir.chmod(0o700)
        except OSError as exc:
            print(f"warning: own plan directory not created: {exc}", file=sys.stderr)

    env = build_child_env(
        stamp_environ, depth_next, os.environ.get("CLAUDE_CODE_SESSION_ID"),
        HOST_OPENCODE if under_opencode else "claude",
    )
    # Always overwritten: a value inherited from an ancestor names that ancestor's
    # difficulty, not the one this spawn's own session has open.
    env.pop(PARENT_DIFFICULTY_ENV, None)
    parent_difficulty = parent_difficulty_env_value(args.session, args.state_root)
    if parent_difficulty is not None:
        env[PARENT_DIFFICULTY_ENV] = parent_difficulty
    # Same rule: an inherited handoff names an ancestor's stage, never this spawn's own;
    # an inherited own-contour session names the spawner's engine session, which an
    # unlinked helper must neither drive nor be gated as.
    env.pop(norm_handoff.NORM_HANDOFF_ENV, None)
    env.pop(OWN_SESSION_ENV, None)
    if handoff_env_value is not None:
        env[norm_handoff.NORM_HANDOFF_ENV] = handoff_env_value
        env[OWN_SESSION_ENV] = own_session
    if under_opencode:
        layout = opencode_spawn.spawn_layout(opencode_spawn.new_spawn_id())
        opencode_spawn.write_layout(layout, opencode_config, opencode_rows)
        atexit.register(opencode_spawn.remove_layout, layout)
        env = opencode_spawn.child_env(env, layout, str(Path(SCRIPTS_DIR) / "opencode-gate-bridge.py"))

    # Snapshot existing transcripts BEFORE spawning so we can identify the
    # child's new jsonl (the parent manager's own live transcript would
    # otherwise win on mtime).
    transcripts_before = _snapshot_transcripts(workdir)
    final_result_grace = final_result_grace_s()
    spawner_stamp = _spawner_session_field(args.session)
    started = time.monotonic()

    # Use Popen so we can print the child's transcript path to stderr early —
    # the parent (manager) can then tail it for monitoring while we block on
    # the child's final JSON output. launch_supervised makes the child a
    # session/process-group leader; install_teardown then reaps that whole group
    # if this wrapper is killed (the harness sends SIGTERM ~5s before SIGKILL, and
    # a manual `kill` of the wrapper lands the same SIGTERM), so the claude -p
    # subtree is never orphaned.
    proc = proc_tree.launch_supervised(
        cmd, env=env, cwd=workdir, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    proc_tree.install_teardown(proc)
    transcript_path: Path | None = None
    stdout_str, stderr_str = "", ""

    # Transcript discovery must run OFF the main thread: the child does not create
    # its transcript until it has read the prompt, and the prompt is only written
    # when communicate_until_final_result() runs below — so a discover-then-communicate
    # ordering (the old argv path could afford, because the prompt was already on the
    # command line) would always miss. The daemon thread polls for the transcript while
    # that call feeds stdin and drains stdout/stderr concurrently, which avoids the
    # pipe-buffer deadlock a manual write()+read() would risk.
    def _announce_transcript() -> None:
        nonlocal transcript_path
        transcript_path = resumed_transcript or _discover_transcript_path(
            workdir, transcripts_before, timeout=10.0
        )
        if transcript_path is not None:
            print(f"spawn-specialist: transcript={transcript_path}", file=sys.stderr, flush=True)
        else:
            print("spawn-specialist: transcript=<not-found-within-10s>", file=sys.stderr, flush=True)

    announcer = threading.Thread(target=_announce_transcript, daemon=True)
    child_session_id: "str | None" = None
    reaped_after_result = False
    final_result: "dict | None" = None
    limit = (opencode_cost.SpendLimit(float(cap), model)
             if under_opencode and args.max_budget_usd is not None else None)
    try:
        if not under_opencode:
            announcer.start()
        stdout_str, stderr_str, reaped_after_result, final_result = communicate_until_final_result(
            proc, prompt, final_result_grace, limit=limit,
        )
        if not under_opencode:
            announcer.join(timeout=11.0)
    finally:
        # Normal completion already reaped the child (no-op here); any abnormal
        # exit (exception, KeyboardInterrupt, timeout) still tears down the whole
        # subtree instead of leaking the claude -p children. Scope deregistration
        # lives in this same finally (not after it) so it fires on every exit
        # path — including one that raises before the result JSON is parsed
        # below — using whatever of {stdout, transcript_path} it managed to get.
        # child_session_id is captured to the outer variable here (rather than
        # recomputed later) so the spawn-costs ledger row below can carry it
        # without a second resolve_child_session_id call.
        proc_tree.kill_tree(proc)
        if under_opencode:
            opencode_payload = opencode_spawn.payload_from_events(stdout_str, model)
            child_session_id = (opencode_payload or {}).get("session_id")
        else:
            child_session_id = resolve_child_session_id(stdout_str, transcript_path)
            if transcript_path is None and child_session_id:
                for candidate in _iter_workdir_transcripts(workdir):
                    if candidate.stem == child_session_id:
                        transcript_path = candidate
                        break
        deregister_child_scope(child_session_id)
    if under_opencode:
        payload = opencode_payload
    else:
        payload = final_result if final_result is not None else _load_json_payload(stdout_str)
    returncode = proc.returncode
    if reaped_after_result:
        # The child was reaped after delivering its result, so its signal status says
        # nothing about the work; the exit code follows the result's own verdict.
        returncode = 1 if isinstance(payload, dict) and payload.get("is_error") else 0
    completed = subprocess.CompletedProcess(args=cmd, returncode=returncode, stdout=stdout_str, stderr=stderr_str)
    duration_ms = int((time.monotonic() - started) * 1000)

    cost_usd: float | None = None
    result_text = completed.stdout
    if payload:
        # Tolerant field lookup — schema may differ across versions.
        result_text = payload.get("result") or payload.get("output") or completed.stdout
        cost_usd = payload.get("cost_usd") or payload.get("total_cost_usd")
    opencode_usage = None
    if limit is not None:
        # A reviewer may have no engine binding. Only this process writes its private
        # store, and the event stream identifies the precise session to charge.
        opencode_usage = opencode_cost.call_usage(stdout_str, home=layout.xdg["XDG_DATA_HOME"])
        cost_usd = opencode_usage.cost
        limit.reconcile(cost_usd)
    elif under_opencode:
        opencode_usage = opencode_cost.spawn_usage(
            own_session, _spawner_session_field(args.session).get("spawner_session"),
            home=layout.xdg["XDG_DATA_HOME"],
        )
        cost_usd = opencode_usage.cost

    with opencode_cost.meter_calls(limit):
        extraction = None if limit and limit.reason else _build_extraction(result_text, args.kind)
    forwarded, ok, parsed_marker = check_planner_return(
        result_text, args.kind, extraction=extraction
    )

    # Classify the CHILD's own terminal condition BEFORE trusting the marker
    # question's answer: a run that never reached the API or was refused for
    # size answers "no marker" for a reason that has nothing to do with the
    # specialist's output being unparseable. Precedence is enforced inside
    # _resolve_child_outcome — a found marker always wins, so this can only
    # relabel a run already headed to MALFORMED/NO_MARKER, never suppress one.
    recovery = child_noanswer_recovery_enabled(constants=constants)
    child_outcome, child_matched = _resolve_child_outcome(
        completed.stdout, completed.stderr, completed.returncode, parsed_marker, usage_limit=recovery
    )
    usage_limit_hit = (
        child_outcome == CHILD_INFRA_FAILURE and child_matched in _USAGE_LIMIT_SIGNATURES
    )
    if usage_limit_hit:
        forwarded = _usage_limit_envelope(child_matched, result_text, completed.stderr)
    elif child_outcome != CHILD_ANSWERED:
        forwarded = _child_outcome_envelope(child_outcome, child_matched, result_text, completed.stderr)

    resume: "ResumeOutcome | None" = None
    resume_spent_usd = 0.0
    resumed_marker: "str | None" = None
    resume_session = resumable_session(payload)
    resume_budget = float(RESUME_BUDGET_USD)
    if args.max_budget_usd is not None:
        spent = limit.total if limit else cost_usd
        resume_budget = 0 if limit and limit.reason else min(resume_budget, float(cap) - float(spent or 0.0))
    if recovery and parsed_marker is None and child_outcome == CHILD_ANSWERED and resume_session and resume_budget > 0:
        resume = _resume_for_marker(
            resume_session, env, workdir, model, resume_carried_args,
            budget_usd=str(resume_budget),
            opencode_cmd=opencode_spawn.resume_argv(args.kind, model, resume_session) if under_opencode else None,
            limit=limit,
        )
        if resume.result_text.strip() and not (limit and limit.reason):
            with opencode_cost.meter_calls(limit):
                resume_extraction = _build_extraction(resume.result_text, args.kind)
            r_forwarded, r_ok, resumed_marker = check_planner_return(
                resume.result_text, args.kind, extraction=resume_extraction
            )
            if r_ok and resumed_marker is not None:
                result_text, extraction = resume.result_text, resume_extraction
                forwarded, ok, parsed_marker = r_forwarded, r_ok, resumed_marker
        if resume.cost_usd is not None:
            # The resumed run reports the session's running total, the first run included.
            resume_spent_usd = max(0.0, resume.cost_usd - (cost_usd or 0.0))
            cost_usd = max(cost_usd or 0.0, resume.cost_usd)
    if under_opencode:
        opencode_spawn.remove_layout(layout)
    # What the child reported is its session's running total; the ledger's cost_usd is
    # what this dispatch spent, the resume included.
    session_total_usd = cost_usd
    if cost_usd is not None:
        cost_usd = max(0.0, cost_usd - session_total_already_logged(child_session_id))
    if limit is not None:
        cost_usd = limit.total
        if limit.reason:
            # A marker already in the pipe cannot authorize another stage after a stop.
            forwarded = f"CHILD_EXHAUSTED: OpenCode spend stop ({limit.reason})."
            child_outcome, completed.returncode, ok = CHILD_EXHAUSTED, 1, False
    if usage_limit_hit or resume is not None:
        fix_firings.append(
            "A", "firing", "usage_limit" if usage_limit_hit else "resume",
            {
                "dispatch_kind": args.kind,
                "child_session": child_session_id,
                "resume_marker": resumed_marker if resume is not None and ok else None,
                "resume_rc": resume.returncode if resume is not None else None,
                "matched": child_matched if usage_limit_hit else None,
            },
            session=args.session or os.environ.get(OWN_SESSION_ENV),
            stage=args.stage_index,
            minutes=(resume.duration_ms / 60000) if resume is not None else 0.0,
            cost_usd=resume_spent_usd,
        )

    routed_marker, _ = parse_marker(forwarded)
    if routed_marker is None:
        marker_source = MARKER_SOURCE_NONE
    elif resume is not None and ok:
        marker_source = MARKER_SOURCE_RESUME
    elif not ok or child_outcome != CHILD_ANSWERED:
        marker_source = MARKER_SOURCE_ENVELOPE
    else:
        marker_source = MARKER_SOURCE_CHILD

    sys.stdout.write(forwarded)
    if not forwarded.endswith("\n"):
        sys.stdout.write("\n")

    # outcome_class defaults to the extraction's own verdict; a matched CHILD_*
    # signature overrides it — this stage's whole point is that "the extractor
    # judged NO_MARKER" is the wrong report when the child never ran at all.
    outcome_class = extraction.outcome if extraction is not None else None
    if child_outcome != CHILD_ANSWERED:
        outcome_class = child_outcome

    log_cost_entry(spawn_cost_entry(
        args, ts=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), cap=cap,
        depth=depth_next, cost_usd=cost_usd, duration_ms=duration_ms, marker=routed_marker,
        marker_source=marker_source, exit_code=completed.returncode, malformed=not ok,
        extraction=extraction, outcome_class=outcome_class, child_session_id=child_session_id,
        transcript_path=transcript_path, topo_pair=topo_pair, topo_plan_sha256=topo_plan_sha256,
        resume=resume, resume_marker=parsed_marker if ok else None,
        resume_spent_usd=resume_spent_usd, child_project_override=child_project_override,
        session_total_usd=session_total_usd, spawner_stamp=spawner_stamp,
        extractor_host=HOST_OPENCODE if under_opencode else HOST_CLAUDE,
        host_fields={
            **({"budget_stop": limit.reason, "auxiliary_usd": limit.auxiliary_usd} if limit else {}),
            **_spawn_host_stamp(payload, stamp_environ),
            **({"models": opencode_usage.models} if opencode_usage is not None else {}),
        }))
    try:
        live.emit_event(
            args.session or os.environ.get(OWN_SESSION_ENV) or os.environ.get("CLAUDE_CODE_SESSION_ID"),
            "spawn", "spawn", {
                "role": "spawned-child", "kind": args.kind, "depth": depth_next, "stage_index": args.stage_index,
                "cost_usd": cost_usd, "duration_ms": duration_ms, "return_marker": routed_marker,
                "child_session_id": child_session_id})
    except Exception:  # telemetry is fail-open; `live` is None when it could not be imported
        pass

    # Soft-warn (no kill, no exit-code change): realized cost exceeding a
    # multiple of the tier LABEL is a cheap calibration signal that the tier's
    # expected size is set too low for this kind of work. It never truncates the
    # spawn — the only kill is the runaway ceiling applied above.
    if cost_usd is not None:
        try:
            label_usd = float(tier_label_usd)
        except ValueError:
            label_usd = 0.0
        if label_usd > 0 and cost_usd > SOFT_WARN_MULT * label_usd:
            print(
                f"spawn-specialist: soft-warn: realized cost_usd={cost_usd} exceeds "
                f"{SOFT_WARN_MULT}x the '{args.budget}' tier label ({tier_label_usd}); "
                f"tier expected-size may be under-set (not a kill — cap is the runaway ceiling {cap}).",
                file=sys.stderr,
            )

    summary_bits = [
        f"spawn-specialist: kind={args.kind}",
        f"budget={args.budget}",
        f"depth={depth_next}",
        f"duration_ms={duration_ms}",
    ]
    if cost_usd is not None:
        summary_bits.append(f"cost_usd={cost_usd}")
    if routed_marker:
        summary_bits.append(f"marker={routed_marker}")
    if not ok:
        summary_bits.append(child_outcome if child_outcome != CHILD_ANSWERED else "MALFORMED")
    print(" ".join(summary_bits), file=sys.stderr)

    return completed.returncode


if __name__ == "__main__":
    sys.exit(main())
