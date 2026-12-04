"""Norm handoff: the order a spawned specialist -- a depth n+1 manager -- receives.

Difficulty removed: a spawned child engine knew nothing of the stage that caused its
spawn, so the child's depth, its parent's norm and the chain of ancestor norms were
rebuilt (or lost) from prose and a bare `AGENT_RECURSION_DEPTH`. The spawn wrapper
writes ONE digest-bound record naming the parent stage's norm, its effective grants,
the child's depth and the ancestor-norm chain, and exports it as
`AGENTCTL_NORM_HANDOFF=<path>:<sha256>`; the child's engine verifies and adopts it as
`SessionState.parent_link`.

This module is the only place that knows the record's shape: the writer
(`scripts/spawn-specialist.py`) and the reader (`cli._adopt_norm_handoff`) both go
through it, so they cannot drift.

It also keeps the child-session record `<state_root>/child-sessions/<parent>-<stage>.json`:
the engine session and workdir of the linked child last spawned for a parent stage, which
a re-dispatch of that stage resumes instead of minting a new session.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import tempfile
from pathlib import Path

from .stage_norm import StageNorm
from .store import safe_session_id

NORM_HANDOFF_ENV = "AGENTCTL_NORM_HANDOFF"
HANDOFF_SCHEMA = "norm-handoff/v1"
HANDOFF_DIRNAME = "handoffs"
# Beside `handoffs/`, never inside the parent's session state: no engine code that loads
# and saves that state reads this directory, so an engine that predates it cannot drop
# or reject the record.
CHILD_SESSIONS_DIRNAME = "child-sessions"


def lineage_entry(parent_session: str, stage_index: int, norm: StageNorm) -> dict:
    return {
        "session": parent_session,
        "stage_index": stage_index,
        "norm_digest": norm.norm_digest(),
        "title": norm.title,
        "done_criterion": norm.done_criterion,
    }


def build_record(
    *,
    parent_session: str,
    stage_index: int,
    kind: str,
    norm: StageNorm,
    grants: list[dict] | None,
    depth: int,
    parent_lineage: list[dict] | None,
    created_at: str | None = None,
    closure_digest: str | None = None,
    resources: list[dict] | None = None,
    rule_patterns: list[str] | None = None,
    permissions_allow: list[str] | None = None,
    add_dirs: list[str] | None = None,
    launch_dir: str | None = None,
    parent_level: int | None = None,
    approved_subplan: dict | None = None,
) -> dict:
    """The handoff record. `parent_lineage` is the parent session's own
    `parent_link.norm_lineage` (None for a session nobody linked); the record's lineage
    extends it by the parent stage's own entry, so the last entry always names the
    stage this child was spawned for. `closure_digest` is the stage's
    `plan.stage_closure_digest`: the plan content the stage's brief was built from.
    `resources` and `rule_patterns` are the stage's `plan_resources.StageResourceSet.to_dict()`
    halves: the typed resources the child may change and the wildcard-tail rules kept as text.
    `permissions_allow` is the child's final `permissions.allow` (kind baselines included): the
    resource-grant hook reads it to leave alone a call the harness already allows. `add_dirs` are the
    directories the child was started with (`--add-dir`), which the harness treats as working directories.
    Both keys are written only when given: a record without them says "unknown", which the hook reads
    as "never deny", not as "empty". `launch_dir` is the directory the child was started in, where the
    harness reads the project's settings from however far the child later `cd`s. `parent_level` is
    the stack level of the plan the parent was running when it handed the stage over: where the
    parent-side copy of the stage's estimate sits, however the parent's stack moves afterwards;
    written only when given (a record without it reads the parent's current level).
    `approved_subplan` is `sub_plan.approved_for_handoff`'s block (the id of the sub-plan the user
    approved, with the reconstruction and its confirmation): written only when given, and a child
    that reads it starts executing; a record without it starts the child as it always did."""
    record = {
        "schema": HANDOFF_SCHEMA,
        "parent_session": parent_session,
        "stage_index": stage_index,
        "kind": kind,
        "norm": norm.to_dict(),
        "norm_digest": norm.norm_digest(),
        "grants": list(grants or []),
        "resources": list(resources or []),
        "rule_patterns": list(rule_patterns or []),
        "depth": depth,
        "norm_lineage": [*(parent_lineage or []), lineage_entry(parent_session, stage_index, norm)],
        "created_at": created_at or dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds"),
    }
    if permissions_allow is not None:
        record["permissions_allow"] = list(permissions_allow)
    if add_dirs is not None:
        record["add_dirs"] = list(add_dirs)
    if launch_dir is not None:
        record["launch_dir"] = launch_dir
    if parent_level is not None:
        record["parent_level"] = parent_level
    if closure_digest is not None:
        record["closure_digest"] = closure_digest
    if approved_subplan is not None:
        record["approved_subplan"] = dict(approved_subplan)
    return record


def approved_block(record: dict) -> "dict | None":
    """The `approved_subplan` block of a handoff record or an adopted link when it is whole (a
    sub-plan id, a reconstruction and a confirmation naming its confirmer and the reconstruction's
    digest), else None: a block that is half there starts no child executing. The one reader of the
    block: the adoption, the spawn's brief and the resume rules all go through it."""
    block = record.get("approved_subplan")
    if not isinstance(block, dict):
        return None
    confirmation = block.get("confirmation")
    if not isinstance(confirmation, dict):
        return None
    parts = (block.get("id"), block.get("reconstruction"),
             confirmation.get("confirmer"), confirmation.get("reconstruction_sha256"))
    if not all(isinstance(part, str) and part for part in parts):
        return None
    return {"id": block["id"], "reconstruction": block["reconstruction"],
            "confirmation": {"confirmer": confirmation["confirmer"],
                             "reconstruction_sha256": confirmation["reconstruction_sha256"]}}


def format_env_value(path: Path | str, sha256: str) -> str:
    return f"{path}:{sha256}"


def write_record(state_root: Path | str, record: dict) -> tuple[Path, str]:
    """Write `record` atomically (temp file + rename) under `<state_root>/handoffs/` and
    return `(absolute path, sha256 of the written bytes)`. The file name carries the
    record's own digest prefix, so two spawns never share a path."""
    payload = (json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    sha = hashlib.sha256(payload).hexdigest()
    directory = Path(state_root) / HANDOFF_DIRNAME
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{safe_session_id(record['parent_session'])}-{record['stage_index']}-{sha[:16]}.json"
    final = (directory / name).absolute()
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".handoff-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return final, sha


def _optional_list(record: dict, key: str) -> "list | None":
    """The record's list under `key`; None when the record does not carry the key (written before it
    existed), which is not the same as an empty list."""
    value = record.get(key)
    return list(value) if isinstance(value, list) else None


def state_root_of(handoff_path: Path | str) -> Path:
    """The state root a handoff file lives under (the inverse of `write_record`'s layout)."""
    return Path(handoff_path).parent.parent


def verify_env_value(raw: str) -> tuple[dict | None, str | None]:
    """Verify an `AGENTCTL_NORM_HANDOFF` value. Returns `(link, None)` -- the dict stored
    as `SessionState.parent_link` -- or `(None, reason)`. Never raises: a handoff that
    cannot be trusted is ignored by the caller, not fatal to the session."""
    value = (raw or "").strip()
    path_text, sep, digest = value.rpartition(":")
    if not sep or not path_text or not digest:
        return None, "malformed value: expected <path>:<sha256>"
    try:
        data = Path(path_text).read_bytes()
    except OSError as exc:
        return None, f"cannot read handoff file {path_text!r}: {exc.strerror or exc}"
    if hashlib.sha256(data).hexdigest() != digest:
        return None, "handoff file bytes do not match the recorded sha256"
    try:
        record = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return None, f"handoff file is not valid JSON: {exc}"
    if not isinstance(record, dict):
        return None, "handoff record is not an object"
    if record.get("schema") != HANDOFF_SCHEMA:
        return None, f"unsupported handoff schema {record.get('schema')!r}"
    try:
        norm = StageNorm.from_dict(record["norm"])
        norm_digest = norm.norm_digest()
    except (KeyError, TypeError, ValueError) as exc:
        return None, f"handoff norm cannot be reconstructed: {exc}"
    if norm_digest != record.get("norm_digest"):
        return None, "handoff norm does not reproduce its norm_digest"
    depth = record.get("depth")
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 1:
        return None, f"handoff depth {depth!r} is not an integer >= 1"
    lineage = record.get("norm_lineage")
    if not isinstance(lineage, list) or not lineage or not isinstance(lineage[-1], dict):
        return None, "handoff norm_lineage is not a non-empty list"
    last = lineage[-1]
    parent_session = record.get("parent_session")
    stage_index = record.get("stage_index")
    if not isinstance(parent_session, str) or not parent_session:
        return None, "handoff parent_session is missing"
    if (last.get("session") != parent_session or last.get("stage_index") != stage_index
            or last.get("norm_digest") != norm_digest):
        return None, "handoff norm_lineage does not end in the parent stage it names"
    link = {
        "handoff": str(Path(path_text)),
        "sha256": digest,
        "parent_session": parent_session,
        "stage_index": stage_index,
        "kind": record.get("kind"),
        "norm_digest": norm_digest,
        "norm": record["norm"],
        "grants": record.get("grants") or [],
        "resources": record.get("resources") or [],
        "rule_patterns": record.get("rule_patterns") or [],
        "permissions_allow": _optional_list(record, "permissions_allow"),
        "add_dirs": _optional_list(record, "add_dirs"),
        "launch_dir": record.get("launch_dir") if isinstance(record.get("launch_dir"), str) else None,
        "parent_level": (record["parent_level"] if isinstance(record.get("parent_level"), int)
                         and not isinstance(record["parent_level"], bool) else None),
        "depth": depth,
        "norm_lineage": lineage,
        "created_at": record.get("created_at") if isinstance(record.get("created_at"), str) else None,
    }
    approved = approved_block(record)
    if approved is not None:
        link["approved_subplan"] = approved
    return link, None


# The `approval.by` of a child that started executing an approved sub-plan instead of planning.
START_APPROVAL_BY = "approved-subplan-start"


def started_approved(state) -> bool:
    """Whether `state` (a child's engine session) is executing the sub-plan the user approved: its
    plan approval was passed by the start, not by a plan of its own, and the link it holds still
    carries the block. A norm-changed resume wipes the approval, so this turns false with it."""
    approval = getattr(state, "approval", None)
    link = getattr(state, "parent_link", None)
    return bool(approval is not None and approval.passed and approval.by == START_APPROVAL_BY
                and link is not None and approved_block(link) is not None)


#: The verbs a started child is told to run next, in the one place every text below (and the
#: brief) reads them from; `STARTED_WAY_ON_VERBS` lists each so a test can check they exist.
START_VERB = "next-stage"
RESULT_VERBS = ("record-result", "verify-final")
DEPARTURE_VERBS = ("declare", "investigate", "critique", "replan")
NORMALIZE_VERB = "normalize"
LEAVE_ORDER_MARKER = "REPLAN:"
STARTED_WAY_ON_VERBS = (START_VERB, *RESULT_VERBS, *DEPARTURE_VERBS, NORMALIZE_VERB)
#: The critique by which a child records that the mismatch is in its parent stage's norm: the
#: record the parent's dispatch verifies before it opens its own difficulty.
PARENT_NORM_CRITIQUE = f"`{DEPARTURE_VERBS[2]} --failure-address normative --norm-target parent`"
_STARTED_CONTINUE = (f"run `{START_VERB}`, do the work, then `{RESULT_VERBS[0]}` and "
                     f"`{RESULT_VERBS[1]}`")
STARTED_DETAIL = ("started on the sub-plan the user approved for the stage you were handed, with no "
                  f"plan of your own to write: {_STARTED_CONTINUE}")
_STARTED_PREFIX = {
    "classify": ("this session is already started: the user approved the sub-plan of its stage, so "
                 "there is nothing to classify; "),
    "plan": ("this session has no plan to write: the user approved the sub-plan of its stage and "
             "the session started on it; "),
    "approve": ("nothing to approve: the start passed this session's plan approval from the user's "
                "approval of the sub-plan; "),
}
_STARTED_PREFIX["submit-plan"] = _STARTED_PREFIX["plan"]
_STARTED_COURSE = (f". To change course inside the approved order run `{'`, `'.join(DEPARTURE_VERBS)}`; "
                   f"to leave the order end the session with `{LEAVE_ORDER_MARKER}`")
_PLAIN_PROPOSAL = "the parent receives the marker as a plain replan proposal"
_PARENT_VERIFIES = "the parent's dispatch verifies that record and opens its own difficulty"


def names_parent_norm(state) -> bool:
    """Whether the open difficulty's critique already records that the fault is in the parent's norm."""
    from . import gates
    difficulty = getattr(state, "difficulty", None)
    return bool(difficulty is not None and difficulty.critique is not None and any(
        target.get("kind") == gates.NORM_TARGET_KIND_PARENT for target in difficulty.norm_targets))


def cycle_entry(state) -> "str | None":
    """How a started session gets from its node into the difficulty cycle (DIAGNOSING, where the
    critique naming the parent's norm runs), the ONE rule every text that names that way reads,
    from (node, whether a stage is active, whether one is ready): a failed stage result opens it,
    and a stage is made active by `next-stage`, which EXECUTING with no active stage and VERIFYING
    with a ready stage both accept; with none ready only a failing `verify-final` opens it. None
    where no verb of the session does: RESOLUTION, whose one way out is the user's `reject`."""
    node = getattr(state, "node", None)
    failed = f"`{RESULT_VERBS[0]} --status failed`"
    if node == "EXECUTING":
        if state.active_stage() is not None:
            return f"run {failed}"
        return f"run `{START_VERB}`, then {failed}"
    if node == "VERIFYING":
        if state.ready_stages():
            return f"run `{START_VERB}`, then {failed}"
        return (f"run `{RESULT_VERBS[1]}`, which opens the cycle if a final check fails "
                "(if they pass this session is at its resolution)")
    return None


def _no_cycle_from(node) -> str:
    reject = "; only the user's `reject` re-opens a stage there" if node == "RESOLUTION" else ""
    return f"this session cannot open the difficulty cycle from node={node}{reject}"


def route_to_parent(state) -> str:
    """What a started session does to hand a decision that is not its own to the parent, read from
    its node and difficulty record: the critique naming the parent's norm is a verb of the
    difficulty cycle, which only DIAGNOSING accepts, so the act named has to start where the
    session is (`critique` out of EXECUTING, or before `declare` and `investigate`, is refused;
    the way into the cycle from the other nodes is `cycle_entry`)."""
    mark = f"end the session with `{LEAVE_ORDER_MARKER}`"
    node = getattr(state, "node", None)
    if node != "DIAGNOSING":
        entry = cycle_entry(state)
        if entry is None:
            cycle = f"; no record the parent can verify can be made from node={node}: {_no_cycle_from(node)}"
        else:
            cycle = (f"; to hand the parent a record it can verify, the difficulty cycle has to be "
                     f"open: {entry}; once it is open run `{DEPARTURE_VERBS[0]}`, "
                     f"`{DEPARTURE_VERBS[1]}` and {PARENT_NORM_CRITIQUE}, and then {mark} -- "
                     f"{_PARENT_VERIFIES}")
        return f"this session cannot decide it: {mark} -- {_PLAIN_PROPOSAL}{cycle}"
    if names_parent_norm(state):
        return (f"this session cannot decide it: your critique already names the parent's norm: "
                f"{mark} -- {_PARENT_VERIFIES}")
    difficulty = state.difficulty
    if difficulty is None or difficulty.declaration is None:
        steps = (DEPARTURE_VERBS[0], DEPARTURE_VERBS[1])
    elif difficulty.investigation is None:
        steps = (DEPARTURE_VERBS[1],)
    else:
        steps = ()
    if steps:
        record = ("record the mismatch: run " + ", then ".join(f"`{v}`" for v in steps)
                  + f", then {PARENT_NORM_CRITIQUE}")
    elif difficulty.critique is None:
        record = f"record the mismatch with {PARENT_NORM_CRITIQUE}"
    else:
        record = (f"record the mismatch with {PARENT_NORM_CRITIQUE} (the difficulty is open: run "
                  f"`{DEPARTURE_VERBS[2]}` again with the cause flags you gave)")
    return (f"this session cannot decide it: {record}, then {mark} -- {_PARENT_VERIFIES}; without "
            f"it {_PLAIN_PROPOSAL}")
RETURN_FOR_DECISION = (
    f"this session cannot wait for the decision: end it with `{LEAVE_ORDER_MARKER}` naming the "
    "condition and the objection id above -- the parent receives it as a plain replan proposal, "
    "records no method approval, and the level named above decides with `condition-decide`; once "
    "decided, the same replan run again in this session passes")
STARTED_NO_METHOD_APPROVAL = (
    "no parent method approval is recorded for this session and none is asked: it started on the "
    "sub-plan the user approved and holds no order version of its own to continue within; the "
    "decision belongs to the one who owns the backstop, the user, through the parent")
_STARTED_PLAN_IN_ORDER = ("this session started on the sub-plan the user approved and holds no plan to "
                          "replace; the plan you gave stays inside the handed order, its check and its "
                          "grants, so it is not needed: ")


def condition_not_recorded(ids, state=None) -> str:
    """The sentence a refusal of `replan --plan` adds when the call named `--breaks-condition`:
    the refusal returns before the objection gate, so the condition break was not raised. The
    plan-less replan that does raise it is accepted only at DIAGNOSING (`planless_replan_refusal`),
    so at any other node the sentence names the way there, from the same rule as `route_to_parent`
    (`cycle_entry`), so one joined refusal never says both that a way exists and that none does."""
    named = ", ".join(f"`{i}`" for i in ids)
    raising = f"`{DEPARTURE_VERBS[3]} --breaks-condition ...`"
    sentence = (f"`--breaks-condition` {named} was not recorded by this refusal: only the plan-less "
                f"{raising} raises the objection that the level which set the condition decides")
    node = getattr(state, "node", None)
    if node is None or node == "DIAGNOSING":
        return sentence
    entry = cycle_entry(state)
    if entry is None:
        return f"{sentence}; it is refused at node={node}, and {_no_cycle_from(node)}"
    return (f"{sentence}; it is refused at node={node}, and is taken at DIAGNOSING: {entry}; once "
            f"the cycle is open complete it (`{'`, `'.join(DEPARTURE_VERBS[:3])}`) and run it there")


def started_next_clause(state) -> str:
    """What a started session does next, read from its node: the verb a refusal names has to be
    one the engine accepts there (`next-stage` in DIAGNOSING is refused)."""
    node = getattr(state, "node", None)
    if node == "EXECUTING" and state.active_stage() is not None:
        return f"do the work of the active stage, then `{RESULT_VERBS[0]}` and `{RESULT_VERBS[1]}`"
    if node == "VERIFYING":
        return f"run `{START_VERB if state.ready_stages() else RESULT_VERBS[1]}`"
    if node == "DIAGNOSING":
        difficulty = state.difficulty
        if difficulty is None or difficulty.declaration is None:
            return f"run `{DEPARTURE_VERBS[0]}` (a stage failed: its difficulty is yours to work)"
        if difficulty.investigation is None:
            return f"run `{DEPARTURE_VERBS[1]}`"
        if difficulty.critique is None:
            return f"run `{DEPARTURE_VERBS[2]}`"
        if names_parent_norm(state):
            return (f"end the session with `{LEAVE_ORDER_MARKER}` (your critique names the parent's "
                    "norm, which this session cannot edit: the parent's dispatch verifies it)")
        normalization = difficulty.normalization
        if normalization is None or not (normalization.factor or "").strip():
            return f"run `{NORMALIZE_VERB}`, then `{DEPARTURE_VERBS[3]}` with no `--plan`"
        return f"run `{DEPARTURE_VERBS[3]}` with no `--plan`"
    if node == "RESOLUTION":
        return "the stage is closed: return `COMPLETED:`"
    return _STARTED_CONTINUE


def started_plan_in_order(state) -> str:
    """The refusal of `replan --plan` for a started session whose plan stays inside the handed
    order: there is no plan to replace, and what the session does next is read from its node by
    the same function every other refusal of a started session reads. At EXECUTING and VERIFYING
    the text also names the way to change course (the plan-less replan is taken only at
    DIAGNOSING, so the way there is `cycle_entry`) and the way to leave the order; the other nodes
    already name their own next verb, and RESOLUTION has no way into the cycle."""
    text = f"{_STARTED_PLAN_IN_ORDER}{started_next_clause(state)}"
    entry = cycle_entry(state)
    if entry is None:
        return text
    return (f"{text}. To change course inside the approved order, open the difficulty cycle: {entry}, "
            f"then `{'`, `'.join(DEPARTURE_VERBS)}` with no `--plan`; to leave the order end the "
            f"session with `{LEAVE_ORDER_MARKER}`")


def started_refusal(state, verb: str) -> "str | None":
    """The refusal text of `verb` on a session that started on the approved sub-plan (naming who
    acts next and with which verb, the one its node accepts), or None when the session did not
    start that way or the verb is not one a started session refuses."""
    if not started_approved(state) or verb not in _STARTED_PREFIX:
        return None
    course = _STARTED_COURSE if verb in ("plan", "submit-plan") else ""
    return f"{_STARTED_PREFIX[verb]}{started_next_clause(state)}{course}"


def child_starts_approved(handoff: dict, prior=None) -> bool:
    """Whether the child a spawn hands `handoff` (a record, or the link adopted from it) executes
    the approved sub-plan: the ONE predicate of "started approved", read by the child's adoption,
    by the spawn's brief and by the resume rules, so the engine and the brief cannot disagree.

    A child with no session yet (or one that has not been linked) starts when the block is whole.
    A resumed child keeps executing only when it had started on this very block (same sub-plan
    id) and the stage's norm is unchanged; any other resume leaves it on the plan path."""
    block = approved_block(handoff)
    if block is None:
        return False
    link = getattr(prior, "parent_link", None)
    if prior is None or link is None:
        return prior is None or getattr(prior, "node", None) == "CLASSIFIED"
    held = approved_block(link)
    return bool(started_approved(prior) and held is not None and held["id"] == block["id"]
                and link.get("norm_digest") == handoff.get("norm_digest"))


RESUME, FRESH, FRESH_LEAVING = "resume", "fresh", "fresh-leaving"


def _kind_of_found_session(prior, recorded_kind: "str | None") -> "str | None":
    """The kind of the spawn that started the found session: the one the spawner wrote into the
    stage's child-session record, else (a record written before it carried one) the kind of the
    link the session adopted. None when neither names one (an engine that never started, a
    handoff refused at adoption, an old record): the session is then of no known kind."""
    return recorded_kind or (getattr(prior, "parent_link", None) or {}).get("kind")


def session_choice(handoff: dict, prior, *, found: bool, is_executor_work: bool,
                   is_review: bool = False, recorded_kind: "str | None" = None) -> str:
    """Which engine session a spawn for a stage takes, the one decision the first spawn, the
    resume, `--prompt-only` and `--dry-run` all read.

    `found` is whether a resumable linked session exists for the stage, `prior` its state (None
    when its engine never started), `is_executor_work` whether the spawn is the executor's work
    spawn, the one that is handed the stage's approved block when the parent holds one,
    `is_review` whether it is a review (a read of the delivery that must not start from the
    context of the session that wrote it), `recorded_kind` the kind the stage's child-session
    record names for the found session (`_kind_of_found_session`).

    A review is always a fresh session that leaves the stage's child record as it is
    (FRESH_LEAVING), whether it finds a session or not, the earlier review's included: it reads the
    delivery from outside, never from the context of the session that wrote it or of an earlier
    review, and it never takes the record the executor's re-dispatch resumes from. A spawn never
    resumes a session another kind's spawn started: it leaves it as it is (FRESH_LEAVING) when it
    is not the executor's work; the executor's work spawn, and a spawn handed a block, gets a
    fresh session that takes the stage's child record from it (FRESH). With a
    block in `handoff`, `is_executor_work` is not read: a spawn handed the block resumes only a
    session that `child_starts_approved`; any other found session is left as it is (a consult's,
    the executor's own plan-path session, one started on another block or on another norm) and a
    fresh session, which starts, takes the stage's child record. Without a block in `handoff` the
    spawn resumes, except that one that is not the executor's work never touches a session that
    started: FRESH_LEAVING, a fresh session that does not take the child record over. (Where the
    work spawn's parent could not be read, `keep_held_block_when_parent_unreadable` then renews
    a held block on the record; it runs after this choice and does not read it.)"""
    if is_review:
        return FRESH_LEAVING
    if not found:
        return FRESH
    kind = _kind_of_found_session(prior, recorded_kind)
    same_kind = kind == handoff.get("kind")
    if kind is not None and not same_kind:
        return FRESH if is_executor_work or approved_block(handoff) is not None else FRESH_LEAVING
    if approved_block(handoff) is not None:
        return RESUME if child_starts_approved(handoff, prior) else FRESH
    if is_executor_work or not started_approved(prior):
        return RESUME
    return FRESH_LEAVING


def child_session_path(state_root: Path | str, parent_session: str, stage_index: int) -> Path:
    return Path(state_root) / CHILD_SESSIONS_DIRNAME / f"{safe_session_id(parent_session)}-{stage_index}.json"


def write_child_session(
    state_root: Path | str, parent_session: str, stage_index: int, *, session: str, workdir: str,
    kind: "str | None" = None,
) -> Path:
    """Record the engine session, spawn workdir and spawn kind of the linked child last spawned
    for `(parent_session, stage_index)`, replacing any earlier record (temp file + rename). The
    kind is what a later spawn reads to tell a session another kind started from its own."""
    return _write_session_record(
        child_session_path(state_root, parent_session, stage_index),
        {"session": session, "workdir": workdir, **({"kind": kind} if kind else {})})


def leaving_session_path(state_root: Path | str, parent_session: str, stage_index: int, session: str) -> Path:
    return Path(state_root) / CHILD_SESSIONS_DIRNAME / (
        f"{safe_session_id(parent_session)}-{stage_index}-leaving-{safe_session_id(session)}.json")


def write_leaving_session(
    state_root: Path | str, parent_session: str, stage_index: int, *, session: str, workdir: str,
    kind: "str | None" = None,
) -> Path:
    """Record a linked child spawned for the stage that does not take the stage's child record
    (`FRESH_LEAVING`: a review, a consult), under a file of its own per session. It authorizes
    the adoption of the spawn's handoff by that session (`child_session_names`) and nothing
    else: no spawn resumes from it, and the record the executor's re-dispatch resumes from is
    not touched."""
    return _write_session_record(
        leaving_session_path(state_root, parent_session, stage_index, session),
        {"session": session, "workdir": workdir, **({"kind": kind} if kind else {})})


def child_session_names(state_root: Path | str, parent_session: str, stage_index: int, session: str) -> bool:
    """Whether the spawner wrote a record for `session` as a linked child of the stage: the
    stage's child record names it, or it has a record of its own as a leaving spawn."""
    record = read_child_session(state_root, parent_session, stage_index)
    if record is not None and record["session"] == session:
        return True
    try:
        leaving = json.loads(
            leaving_session_path(state_root, parent_session, stage_index, session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(leaving, dict) and leaving.get("session") == session


def _write_session_record(final: Path, body: dict) -> Path:
    final.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(body, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(dir=final.parent, prefix=".child-session-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp, final)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return final


def read_child_session(state_root: Path | str, parent_session: str, stage_index: int) -> dict | None:
    """The `{"session", "workdir", "kind"}` record of the previous linked child of the stage
    (`kind` None for a record written without one), or None when there is none or it cannot
    be read -- a fresh child is then spawned."""
    try:
        record = json.loads(child_session_path(state_root, parent_session, stage_index).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    session, workdir = record.get("session"), record.get("workdir")
    if not (isinstance(session, str) and session and isinstance(workdir, str) and workdir):
        return None
    kind = record.get("kind")
    return {"session": session, "workdir": workdir, "kind": kind if isinstance(kind, str) and kind else None}
