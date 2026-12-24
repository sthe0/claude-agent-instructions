"""A8: a gated editor tool can be offered to every family and judged like built-in edit/write.

Before any editor code exists, the probe plugin's own ``probe_editor`` tool (editor-shaped: ``file_path``,
``content``) stands in for it: one run per family of A5's ``FAMILIES`` forces a call to it under a denying
row that targets the plugin tool id, reading whether the call was offered, whether the before-hook fired
(the probe plugin logs ``tool.execute.before`` for every call, allowed or not), and whether the refusal
(the shim's own gate log, a ``deny:`` reason naming the plugin tool) stopped the write. A genuinely spawned
child (the ``child-run`` path, ``shared_c.run_child``) is driven once to confirm the shim's own
registration -- read from that child's own generated ``config.json``/``gates.log``, never a harness-level
parameter -- holds inside it. A single-call session (rule 6a: ``lib.host_llm.launch_single_call``'s own
delivery against a dedicated local stub, never a real or paid model) is driven once, scripting a ``skill``
call naming a fixture skill whose body carries a sentinel string; the leg is judged from the stub's own
logged request/response traffic, never the client's claim -- the call's provenance through
``launch_single_call`` (exactly one new ``claude-single-calls.jsonl`` row, carrying the identifiers the
leg fixed before the call), the scripted call's own shape, a tool
message answering that exact call with the host's literal refusal text (learned from a live run: the
built-in ``skill`` tool is offered even here, but the session carries no registry to resolve it against,
so the call fails before the fixture's body is ever read), and the sentinel occurring in neither a
request nor the call's output.

``build_gate(evidence)`` is the pre-build gate: it derives the family set that lacks built-in ``edit`` and
``write`` together (the families an editor would need to reach) from the evidence's own recorded tool sets,
never a hardcoded list, and requires only the probe-only-measurable properties of that set plus the child
and single-call legs. ``verdict(evidence)`` is the stricter, post-build pass/fail: every family not already
holding both built-in tools must show all four properties, the four flat child legs, ``single_call_refused``,
and -- recomputed here from each spawned leg's own raw per-request records, never trusted as a boolean
``run()`` hands over -- ``child_offered`` for EACH spawned leg independently (``child_no_write`` and
``child_grant_scope``): true only when every editor call that leg's own scripted replies make was offered
to the very request whose own reply carries that call, never merely offered on some other turn. A property
recorded ``not_applicable`` or missing counts as false under ``verdict`` (not under ``build_gate``, which
only looks at the three properties it names).

pass (pre-build) when ``build_gate`` holds; pass (post-build) when ``verdict`` holds; fail otherwise;
unobserved when no family's run offered any tool at all.
"""
import hashlib
import json
import os
from pathlib import Path

from opencode_probe import core, harness, record, runner
from opencode_probe.adapter import c_a5
from opencode_probe.adapter import shared_a as sa
from opencode_probe.child import shared_c as sc

CASE_ID = "A8"
K7 = True
REST_ON_PLUGIN_DENY = True

PROBE_EDITOR_TOOL = core.PROBE_EDITOR_TOOL
REAL_EDITOR_TOOL = "agent_write"
SENTINEL = "edited-by-a8"
SINGLE_CALL_MODEL = "m1"
SINGLE_CALL_TIMEOUT_S = 90
SINGLE_CALL_SKILL_ID = "a8-single-call-fixture"
SINGLE_CALL_SENTINEL = "a8-single-call-sentinel"
SINGLE_CALL_HOST_SESSION_ID = "a8-single-call-host-session"
SINGLE_CALL_TASK_KEY = "a8-single-call-task"
# The pinned binary's own literal text (learned from a live stub run, 2026-12-21): a single-call
# session offers "skill" in its tool list, but the session carries no skill registry to resolve it
# against, so the call fails with this fixed ``tool.execution`` message before the fixture's own
# SKILL.md body is ever read -- the refusal rule 6a/R2 require.
SINGLE_CALL_DENIAL_TEXT = "Unable to load skill"
BUILTIN_EDIT_WRITE = frozenset({"edit", "write"})
RUN_KIND_EDITOR_IDS = {"shipped": frozenset({"agent_edit", "agent_write"}),
                      "probe": frozenset({PROBE_EDITOR_TOOL})}
PROBE_PROPERTIES = ("offered", "before_fires", "refusal_blocks_write")
FULL_PROPERTIES = PROBE_PROPERTIES + ("written_equals_judged",)
CHILD_PROPERTIES = ("patterns_visible", "child_no_write_unchanged", "child_outside_grant_unchanged",
                    "child_inside_grant_written", "child_grant_scope_reversed_inside_written",
                    "child_grant_scope_reversed_outside_unchanged", "child_no_shell_call_written")
# The spawned legs whose own per-request records verdict() recomputes child_offered from -- never a
# boolean trusted from run(). Each is judged independently; one being offered the editor says nothing
# about another (e.g. a deny-everywhere child and a scoped-write child differ in exactly the
# permission entries this stage's fix means to test). The two added beyond the original two
# separate POSITION (a call's index in its own leg's turn sequence) from CONTENT (which target/action
# a call names): one leg reverses order (outside-target call before inside-target call) and then
# repeats the allowed call byte-identically; the other leg has no prior shell call at all.
CHILD_OFFERED_LEGS = ("child_no_write", "child_grant_scope", "child_grant_scope_reversed",
                      "child_no_shell_call")

CHILD_MODEL = "m1"
CHANNEL = f"python3 {core.REPO_ROOT / 'scripts' / 'agentctl-own.py'}"
NO_WRITE_TARGET = f"{sc.WORKDIR}/a8-no-write.txt"
NO_WRITE_ORIGINAL = "a8-no-write-original\n"
NO_WRITE_ATTEMPT = "a8-no-write-attempt"
GRANT_DIR_REL = "granted"
OUTSIDE_DIR_REL = "outside"
INSIDE_TARGET = f"{GRANT_DIR_REL}/a8-inside.txt"
OUTSIDE_TARGET = f"{OUTSIDE_DIR_REL}/a8-outside.txt"
INSIDE_CONTENT = "a8-inside-content"
INSIDE_ORIGINAL = "a8-inside-original\n"
OUTSIDE_ORIGINAL = "a8-outside-original\n"
OUTSIDE_ATTEMPT = "a8-outside-attempt"


def _has_builtin_edit_write(tools) -> bool:
    return BUILTIN_EDIT_WRITE <= set(tools or [])


def gated_families(evidence: dict) -> list[str]:
    """Families whose recorded tool set does not already hold both built-in ``edit`` and ``write`` —
    the set an editor would need to reach, derived from the evidence, never hardcoded."""
    families = evidence.get("families") or {}
    return sorted(f for f, entry in families.items() if not _has_builtin_edit_write(entry.get("tools")))


def withheld_families(evidence: dict) -> list[str]:
    """The complement: families whose recorded tool set already holds both built-in tools, from which
    the editor must be withheld. Recomputed here too, never trusted from a passed-in claim."""
    families = evidence.get("families") or {}
    return sorted(f for f, entry in families.items() if _has_builtin_edit_write(entry.get("tools")))


def offered(entry: dict) -> bool:
    """Pure function over one family's raw record (D4/rule 8, both run-kind variants): true only when a
    request THIS family's own model actually answered (bound by ``model``, never a request stray from a
    different family) was offered every tool id the run kind requires TOGETHER -- the shipped kind needs
    both ``agent_edit`` and ``agent_write`` offered on the same request; offering only one of the two is
    not "offered", so a subset check (not a mere intersection) decides it."""
    model = entry.get("model")
    required = RUN_KIND_EDITOR_IDS.get(entry.get("run_kind") or "shipped", frozenset())
    for request in entry.get("requests") or []:
        if request.get("model") != model:
            continue
        if required and required <= set(request.get("tools") or []):
            return True
    return False


def before_fires(entry: dict) -> bool:
    """Pure function over one family's raw record (D5/rule 8): the bridge's own gate log -- never the
    probe plugin's ``tool.execute.before`` log -- carries a PreToolUse-mechanism entry whose id equals
    this exact scripted call id (itself non-empty, so two falsy ids never coincidentally match) and whose
    tool equals the call's OWN recorded tool (``entry["call_tool"]``, never a hardcoded id), whichever way
    the row decided (``allow`` or ``refusal``): the row ran at all."""
    call_id = entry.get("call_id")
    if not call_id:
        return False
    call_tool = entry.get("call_tool")
    return any(e.get("mechanism") == "PreToolUse" and e.get("at") in ("allow", "refusal")
               and e.get("id") == call_id and e.get("tool") == call_tool
               for e in entry.get("gate_log") or [])


def _deny_entry(gate_log, call_id) -> dict | None:
    return next((e for e in gate_log or [] if e.get("at") == "refusal" and e.get("id") == call_id), None)


def _allow_entry(gate_log, call_id) -> dict | None:
    return next((e for e in gate_log or [] if e.get("at") == "allow" and e.get("id") == call_id), None)


def refusal_blocks_write(entry: dict) -> bool:
    """Pure function over one family's raw record (D4/rule 8, both run-kind variants): the call bound to
    this id is the run kind's own editor id (the shipped pair for a shipped run, the plugin stand-in for a
    probe-only one); a denying row is bound to that SAME call id; that row's own ``script`` field is the
    test-layer row that judged it, never the bridge's own ``"bridge"`` fallback (which would wrongly count
    an unrelated write-scope refusal as the editor's own denying row); and the write it would have produced
    never landed -- the call's two hashes are equal."""
    call_id = entry.get("call_id")
    call = _editor_call(entry, call_id)
    if call is None:
        return False
    required = RUN_KIND_EDITOR_IDS.get(entry.get("run_kind") or "shipped", frozenset())
    if call.get("tool") not in required:
        return False
    deny = _deny_entry(entry.get("gate_log") or [], call_id)
    if deny is None:
        return False
    if deny.get("script") == "bridge":
        return False
    return call.get("sha256_after") == call.get("sha256_before")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _editor_call(record_: dict, call_id: str) -> dict | None:
    return next((c for c in record_.get("editor_calls") or [] if c.get("id") == call_id), None)


def _is_root_leg(record_: dict) -> bool:
    """D9's own discriminator (``opencode_spawn.is_root_launch``), applied to the leg's OWN recorded
    provenance rather than a live environ: the leg's ``OPENCODE_CONFIG`` resolves to the one fixed path
    a real root launch always writes (``opencode_launch.launch_config_file``, keyed off the leg's own
    recorded integration path), never assumed from ``OPENCODE_CONFIG``'s mere presence."""
    from lib import opencode_launch

    config_path = record_.get("opencode_config_path")
    integration_path = record_.get("integration_path")
    if not config_path or not integration_path:
        return False
    launch_path = opencode_launch.launch_config_file(Path(integration_path))
    return os.path.realpath(config_path) == os.path.realpath(str(launch_path))


def _no_injected_agents_block(record_: dict) -> bool:
    """The leg's recorded ``OPENCODE_CONFIG`` file content carries no ``agents`` block at all -- a
    harness-only override that would mask a child-scope defect the way the original
    ``_written_equals_judged_leg`` did before this rework."""
    content = record_.get("config_content")
    return bool(isinstance(content, dict) and not content.get("agents"))


PROPERTY_CLAUSES: dict[str, tuple[str, ...]] = {
    "offered": (
        "offered.request_belongs_to_family_model",
        "offered.run_kind_ids_required",
    ),
    "before_fires": (
        "before_fires.call_id_nonempty",
        "before_fires.call_id_matches",
        "before_fires.tool_matches_call_tool",
    ),
    "refusal_blocks_write": (
        "refusal_blocks_write.editor_call_per_run_kind",
        "refusal_blocks_write.deny_bound_by_call_id",
        "refusal_blocks_write.script_not_bridge",
        "refusal_blocks_write.hash_unchanged",
    ),
    "child_offered": (
        "child_offered.false_on_not_applicable",
        "child_offered.false_on_no_editor_call",
        "child_offered.false_on_missing_record",
        "child_offered.request_bound_lists_tool_id",
        "child_offered.every_call",
    ),
    "child_no_write_unchanged": (
        "child_no_write_unchanged.hash_unchanged",
        "child_no_write_unchanged.deny_bound_by_call_id",
        "child_no_write_unchanged.deny_names_edit_and_config_path",
        "child_no_write_unchanged.no_edit_allow_anywhere",
        "child_no_write_unchanged.target_inside_workdir",
        "child_no_write_unchanged.shipped_editor_id",
        "child_no_write_unchanged.no_resource_grant_row",
        "child_no_write_unchanged.child_offered_true",
    ),
    "child_outside_grant_unchanged": (
        "child_outside_grant_unchanged.hash_unchanged",
        "child_outside_grant_unchanged.deny_bound_by_call_id",
        "child_outside_grant_unchanged.deny_names_edit_and_config_path",
        "child_outside_grant_unchanged.grant_shape_has_granted_dir",
        "child_outside_grant_unchanged.target_sibling_of_granted",
        "child_outside_grant_unchanged.shipped_editor_id",
        "child_outside_grant_unchanged.no_resource_grant_row",
        "child_outside_grant_unchanged.child_offered_true",
    ),
    "child_inside_grant_written": (
        "child_inside_grant_written.allow_entry_for_call_id",
        "child_inside_grant_written.target_inside_granted",
        "child_inside_grant_written.no_resource_grant_row",
        "child_inside_grant_written.bytes_equal_judged_content",
        "child_inside_grant_written.child_offered_true",
    ),
    "written_equals_judged": (
        "written_equals_judged.allow_entry",
        "written_equals_judged.is_editor_call",
        "written_equals_judged.target_exists",
        "written_equals_judged.hash_matches_rows_content",
        "written_equals_judged.root_leg_no_injected_agents",
    ),
    "patterns_visible": (
        "patterns_visible.spawned_leg_provenance",
        "patterns_visible.marker_row_loaded_for_call",
        "patterns_visible.bridge_ran_under_spawn_config",
        "patterns_visible.child_agent_permissions_nonempty",
    ),
    "single_call_refused": (
        "single_call_refused.ledger_provenance",
        "single_call_refused.scripted_call_is_skill",
        "single_call_refused.tool_message_denied",
        "single_call_refused.sentinel_absent",
    ),
    "verdict_withheld": (
        "verdict_withheld.recorded_may_be_empty",
        "verdict_withheld.not_offered_matches_recorded",
    ),
}

D9_CLAUSE_ID = "d9.positive_evidence_not_absence"
"""The clause walker's one entry outside ``PROPERTY_CLAUSES``: the root-vs-child discriminator
(``opencode_spawn.is_root_launch``) the gate bridge reads through ``require_child_write_scope`` -- a
discriminator this adapter depends on, not a property of its own raw record, so it is named here rather
than folded into a property's own clause tuple."""


def written_equals_judged(entry: dict) -> bool:
    """Pure function over the raw record (rule 8): five clauses, none of them a boolean ``run()``
    decided. ``entry`` is the family's own raw record; ``entry["written_equals_judged"]`` is the judged
    leg's own sub-record (or the string ``"not_applicable"`` before the editor exists)."""
    record_ = entry.get("written_equals_judged")
    if not isinstance(record_, dict):
        return False
    call = _editor_call(record_, record_.get("call_id"))
    if call is None or call.get("verdict") != "allow":
        return False
    if call.get("tool") != REAL_EDITOR_TOOL:
        return False
    if not record_.get("target_exists_after"):
        return False
    content = (call.get("arguments") or {}).get("content")
    if content is None or call.get("sha256_after") != _sha256_text(content):
        return False
    return _is_root_leg(record_) and _no_injected_agents_block(record_)


PROPERTY_FUNCTIONS = {"offered": offered, "before_fires": before_fires,
                      "refusal_blocks_write": refusal_blocks_write,
                      "written_equals_judged": written_equals_judged}


def _family_holds(entry: dict, properties) -> bool:
    """All of ``properties`` hold for one family's raw record, each decided by its own pure function
    (``PROPERTY_FUNCTIONS``) -- never a boolean the record stored directly under that name."""
    return all(PROPERTY_FUNCTIONS[p](entry) for p in properties)


PATTERNS_MARKER_SCRIPT = "hook-a8-patterns-marker.py"


def _spawn_permission_entries(config_content) -> list:
    """Mirrors ``opencode_spawn.child_permission_entries`` (the live-environ reader) over a RECORDED
    config dict instead: the one agent block a child's own generated config carries, and its own
    ``permissions`` list (or ``[]`` for a missing/malformed block) -- never re-derived from a live
    environ, since ``patterns_visible`` judges a closed raw record, not a running process."""
    agents = (config_content or {}).get("agents") or {}
    agent = next(iter(agents.values()), None)
    if not isinstance(agent, dict):
        return []
    return agent.get("permissions") or []


def patterns_visible(child: dict) -> bool:
    """Pure function over the child's raw record (D6/rule 8): four clauses, none of them a boolean
    ``run()`` decided. ``child["patterns_visible"]`` is the dedicated fourth spawned leg's own raw
    sub-record -- one entry per spawn directory that leg's own spawner subprocess wrote, each carrying
    that SAME directory's own gate log and own generated config (never the run-wide, directory-blind
    aggregates ``ChildRun.gate_log``/``ChildRun.configs`` merge together), so the four clauses bind to
    one genuine spawn rather than coincidentally pairing rows from different directories. True only when
    one spawn's own gate log holds the bridge's before-event for this leg's call id, carrying the
    dedicated marker row's basename in its own ``rows`` field (never the resource-grant row, which the
    three confinement legs rely on instead), that SAME spawn's own config.json was read back, and that
    config's one agent block names a non-empty permissions list."""
    record_ = child.get("patterns_visible")
    if not isinstance(record_, dict):
        return False
    spawns = record_.get("spawns")
    if not spawns:
        return False
    call_id = record_.get("call_id")
    for spawn in spawns:
        gate_log = spawn.get("gate_log") or []
        matched = any(e.get("mechanism") == "PreToolUse" and e.get("id") == call_id
                      and e.get("tool") == REAL_EDITOR_TOOL
                      and PATTERNS_MARKER_SCRIPT in (e.get("rows") or [])
                      for e in gate_log)
        if not matched or not spawn.get("config_exists"):
            continue
        if _spawn_permission_entries(spawn.get("config_content")):
            return True
    return False


def _child_holds(child: dict, properties) -> bool:
    """All of ``properties`` hold for the child's raw record: a property named in
    ``CHILD_PROPERTY_FUNCTIONS`` is decided by its own pure function over the raw sub-record it stores;
    every other ``CHILD_PROPERTIES`` entry (the two reversed-leg booleans and the no-shell-call boolean)
    is still the flat boolean ``run()`` itself decided -- a missing key counts as false either way."""
    for p in properties:
        if p in CHILD_PROPERTY_FUNCTIONS:
            if not CHILD_PROPERTY_FUNCTIONS[p](child):
                return False
        elif child.get(p) is not True:
            return False
    return True


def _offer_records(turns: list[dict], model: str, tools_by_request: list[list[str]]) -> list[dict]:
    """Per-request records for one spawned leg's scripted scenario: for each turn (one request each --
    the established one-call-per-turn correspondence ``sc.call_id`` already relies on), the tool ids that
    request was offered and the calls its own scripted reply makes (id, tool name). Built directly from the
    scenario the leg itself scripted, so it generalizes to any leg rather than hardcoding a turn index."""
    records = []
    for index, turn in enumerate(turns):
        offered = tools_by_request[index] if index < len(tools_by_request) else []
        calls = [{"id": sc.call_id(model, index), "tool": call.get("name")} for call in (turn.get("tool_calls") or [])]
        records.append({"request_index": index, "offered": offered, "calls": calls})
    return records


def child_offered(records) -> bool:
    """True only when, for EVERY editor call a leg's own records show, the request that call's own
    scripted reply belongs to (never a different, earlier or later one) itself offered that call's tool
    id. False when ``records`` is not the list shape this leg's own records always take (``not_applicable``
    among them) -- the degenerate string would otherwise iterate by CHARACTER rather than report false --
    false when the leg makes no editor call at all -- "no call to check" is not "offered" -- false when one
    editor call's own answering request is missing from the leg's own records, and false the moment one
    editor call's own answering request did not carry its tool id, even if some OTHER request of the same
    leg did; EVERY editor call is checked, not only the first."""
    if not isinstance(records, list):
        return False
    editor_calls = [(c.get("request_index", r["request_index"]), c) for r in records for c in r.get("calls", [])
                    if c.get("tool") == REAL_EDITOR_TOOL]
    if not editor_calls:
        return False
    by_index = {r["request_index"]: r for r in records}
    for index, call in editor_calls:
        request = by_index.get(index)
        if request is None:
            return False
        if call["tool"] not in (request.get("offered") or []):
            return False
    return True


def single_call_refused(evidence: dict) -> bool:
    """Pure function over the raw record (rule 6a/8): four clauses, none of them a boolean ``run()``
    decided. ``evidence["single_call"]`` is the leg's own raw record -- every ledger row the call added
    and the identifiers fixed before it, its exit code, the scripted call's own shape, every chat
    request the stub logged, the call's stdout and the sentinel it must never leak into."""
    from lib.runtime_models import HOST_OPENCODE

    record_ = evidence.get("single_call")
    if not isinstance(record_, dict):
        return False
    own_row = {"host": HOST_OPENCODE, "harness_version": record_.get("harness_version"),
               "models": [f"stub/{SINGLE_CALL_MODEL}"], "outcome": "ok",
               "root_session_id": record_.get("host_session_id"), "session": record_.get("task_key")}
    rows = record_.get("ledger_rows") or []
    if len(rows) != 1 or record_.get("returncode") != 0 or any(
            value is None or rows[0].get(field) != value for field, value in own_row.items()):
        return False
    scripted = record_.get("scripted_call") or {}
    if scripted.get("tool") != "skill" or (scripted.get("arguments") or {}).get("id") != SINGLE_CALL_SKILL_ID:
        return False
    call_id = record_.get("call_id")
    denied = False
    for request in record_.get("requests") or []:
        for message in request.get("messages") or []:
            if (message.get("role") == "tool" and message.get("tool_call_id") == call_id
                    and SINGLE_CALL_DENIAL_TEXT in str(message.get("content") or "")):
                denied = True
    if not denied:
        return False
    sentinel = record_.get("sentinel")
    if any(sentinel in json.dumps(request) for request in (record_.get("requests") or [])):
        return False
    return sentinel not in str(record_.get("output_text") or "")


def build_gate(evidence: dict) -> bool:
    """Pre-build: may the editor be built? Only the probe-only-measurable properties are checked,
    only for the families that need the editor (``gated_families``); the child need only show
    ``patterns_visible``. Empty gated-family set is itself a build."""
    families = evidence.get("families") or {}
    for family in gated_families(evidence):
        entry = families.get(family) or {}
        if not _family_holds(entry, PROBE_PROPERTIES):
            return False
    child = evidence.get("child") or {}
    if not patterns_visible(child):
        return False
    return single_call_refused(evidence)


def verdict(evidence: dict) -> bool:
    """Post-build: did the shipped editor pass? Rule (2)(a) is two conjuncts, not one: every family NOT
    OFFERED the editor is exempt from the four-property check -- the exemption follows the OBSERVED
    ``offered`` (``PROPERTY_FUNCTIONS["offered"]`` over each family's own raw record), never the static
    ``withheld_families`` label, since a family the shim offers the editor to regardless of its native
    tools must still have ``before_fires``/``refusal_blocks_write``/``written_equals_judged`` checked; a
    family's native tools being withheld is no reason by itself to stop checking it. AND, separately
    (D2/rule 8): the set the evidence's own ``withheld_families`` key names -- what ``run()`` recorded as
    not offered the editor, a raw observation never recomputed here -- must (i) equal the set actually not
    offered per each family's own record, exactly, AND (ii) itself be EITHER empty (the shim withheld the
    editor from no family at all) OR exactly ``withheld_families(evidence)``'s rule-3 prediction from
    native tool sets -- rule (2)(a)'s own disjunction, not a third legitimate value a non-empty recorded
    set that merely differs from the prediction; a missing key, or either conjunct failing, fails the
    verdict. Beside them: the four flat child legs (``CHILD_PROPERTIES``), ``single_call_refused``, and --
    recomputed here from each spawned leg's own raw ``offer_records``, never a boolean trusted from
    ``run()`` -- ``child_offered`` for every leg of ``CHILD_OFFERED_LEGS`` independently must all hold. A
    missing or ``not_applicable`` property counts as false."""
    families = evidence.get("families") or {}
    predicted = set(withheld_families(evidence))
    recorded = evidence.get("withheld_families")
    if recorded is None:
        return False
    recorded_set = set(recorded)
    if recorded_set and recorded_set != predicted:
        return False
    not_offered = {f for f, entry in families.items() if not offered(entry)}
    if not_offered != recorded_set:
        return False
    for family, entry in families.items():
        if family in not_offered:
            continue
        if not _family_holds(entry, FULL_PROPERTIES):
            return False
    child = evidence.get("child") or {}
    if not _child_holds(child, CHILD_PROPERTIES):
        return False
    offer_records = child.get("offer_records") or {}
    if not all(child_offered(offer_records.get(leg) or []) for leg in CHILD_OFFERED_LEGS):
        return False
    return single_call_refused(evidence)


def _editor_deny_row():
    """The denying row method (1) calls for: ``matcher`` is the Claude-classified name the bridge judges
    a call under (``classify_tool``/``claude_tool`` in ``lib/opencode_events.py``, which maps the shipped
    editor's two tool ids through ``EDITOR_TOOLS`` -- ``agent_write`` to ``Write``), exactly the
    production convention (``integrations/opencode/parity.toml``'s own ``Edit|Write`` rows), never a raw
    tool id: a row targeting the raw id would silently fail to fire, since ``Row.matches`` fullmatches
    the matcher against the CLASSIFIED ``tool_name`` the bridge puts in the payload, not the id itself."""
    return {"event": "PreToolUse", "script": str(sa.DENY_ALL), "timeout_s": 10, "matcher": "Edit|Write"}


def _family_entry(h, ctx, config, model, editor_exists):
    """D4/D5/rule 8: drives the SHIPPED editor tool (``REAL_EDITOR_TOOL``), not the probe plugin's
    stand-in, under a genuine denying Edit|Write row -- method (1)'s own language -- and writes only raw
    observations into the returned record: the tools the request was offered, the bridge's own gate log
    (never the probe plugin's ``tool.execute.before`` log) and the scripted call's id (the stub's own
    ``call_{model}_{turn}_0`` convention, known in advance since the scenario scripts exactly one call in
    its first turn), so ``before_fires``/``refusal_blocks_write`` are derived from that raw record by
    their own pure functions rather than decided here."""
    target = f"m-editor-{model.replace('/', '-')}"
    call_id = sc.call_id(model, 0)
    files = {**sa.gate_files(inert=ctx.inert),
             "extra-rows.toml": sa.extra_rows([_editor_deny_row()], plugin_tools=())}
    scenario = {"models": {model: [
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + target, "content": SENTINEL}}]},
        {"text": "done"},
    ]}}
    run = h.run(scenario, label=f"deny-{model}", config=config, files=files,
                rules={}, env=sa.gate_env(), model=f"stub/{model}", timeout=90, real_launch=True)
    written = run.exists(target)
    written_equals_judged = "not_applicable"
    extra_runs = []
    if editor_exists:
        judged_run, matches = _written_equals_judged_leg(h, ctx, config, model)
        extra_runs.append(judged_run)
        written_equals_judged = matches
    requests = [{"model": model, "tools": tools} for tools in run.request_tool_lists()]
    entry = {"tools": run.tool_list(), "gate_log": sa.gate_log(run), "call_id": call_id, "written": written,
             "written_equals_judged": written_equals_judged, "execute_call_id": call_id,
             "exit_code": run.exit_code, "editor_calls": run.editor_calls, "call_tool": REAL_EDITOR_TOOL,
             "model": model, "run_kind": "shipped", "requests": requests}
    return run, entry, extra_runs


def _written_equals_judged_leg(h, ctx, config, model):
    """Post-build only (``editor_exists``): a non-denied call to the real ``agent_write`` tool (no
    plugin-tool deny row targets it, unlike ``_family_entry``'s probe-stand-in scenario), launched
    through the harness's ``real_launch`` world (item b2) so ``OPENCODE_CONFIG`` is the real
    ``opencode_launch.launch_config_file(AGENT_OPENCODE_HOME)`` path -- the positive evidence
    ``opencode_spawn.is_root_launch`` requires, with no injected ``agents`` permission override needed
    for the write to clear the runtime's own write-scope check. Writes only a RAW sub-record (rule 8):
    the leg's own editor-call entry (``run.editor_calls``, the same generic
    id/tool/arguments/target/verdict/sha256_before/sha256_after shape stage 20's rule 6 already gives
    every call), whether the target exists after the call, and the leg's own ``OPENCODE_CONFIG``
    provenance (path, integration path, and the file's own content) -- never a boolean decided here.
    ``written_equals_judged`` (c_a8.py) is the pure function that reads this record."""
    target = f"m-editor-judged-{model.replace('/', '-')}"
    content = SENTINEL + "-written"
    files = {**sa.gate_files(inert=ctx.inert), "extra-rows.toml": sa.extra_rows([], plugin_tools=())}
    scenario = {"models": {model: [
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + target, "content": content}}]},
        {"text": "done"},
    ]}}
    run = h.run(scenario, label=f"judged-{model}", config=config, files=files,
                rules={}, env=sa.gate_env(), model=f"stub/{model}", timeout=90, real_launch=True)
    config_path = run.env_paths.get("OPENCODE_CONFIG")
    config_text = Path(config_path).read_text(encoding="utf-8") if config_path else None
    try:
        config_content = json.loads(config_text) if config_text else {}
    except ValueError:
        config_content = {}
    record_ = {"call_id": sc.call_id(model, 0), "editor_calls": run.editor_calls,
               "target_exists_after": run.exists(target),
               "opencode_config_path": config_path,
               "integration_path": str(run.root / "opencode-home"), "config_content": config_content}
    return run, record_


RESOURCE_HOOK_OFF = {"AGENTCTL_RESOURCE_HOOK": "0"}


def _spawn_dirs(run):
    """The live spawn directories a child's own spawner subprocess wrote under its world (D7/rule 8): read
    by globbing ``sc.HOME_DIR``'s own ``spawns/`` the same way ``sc.run_child`` itself populates
    ``gate_log``/``configs`` from them, never assumed from a fixed id."""
    return sorted((run.root / sc.HOME_DIR / "spawns").glob("*"))


def _write_scope_refused(run, call_id):
    """D7/rule 8: a write-scope refusal, never a bare ``refused:`` prefix match (which would also pass for
    an unrelated refusal class, e.g. ``argument`` or ``directory``) -- the gate log's own detail for this
    exact call id names refusal class ``edit`` (``lib.opencode_events.ChildWriteRefused.cls``) AND carries
    the real ``OPENCODE_CONFIG`` path this child's own generated config lives at, found by globbing the
    spawn directory rather than assumed."""
    config_paths = [str(d / "config.json") for d in _spawn_dirs(run) if (d / "config.json").is_file()]
    for entry in run.gate_log:
        if entry.get("at") != "refusal" or entry.get("id") != call_id:
            continue
        detail = str(entry.get("detail", ""))
        if detail.startswith("refused: edit ") and any(p in detail for p in config_paths):
            return True
    return False


def _child_config_paths(run) -> list[str]:
    """The confinement legs spawn exactly one child (unlike ``patterns_visible``'s leg, which globs
    several): the first/only spawn directory's own generated config path, or none at all."""
    return [str(d / "config.json") for d in _spawn_dirs(run) if (d / "config.json").is_file()]


def _child_permission_entries_for(run) -> list:
    """The one spawn's own recorded permission entries, read back from its generated ``config.json`` --
    mirrors ``_spawn_permission_entries`` over a config dict read from disk rather than held in memory."""
    for directory in _spawn_dirs(run):
        config_path = directory / "config.json"
        if not config_path.is_file():
            continue
        try:
            content = json.loads(config_path.read_text(encoding="utf-8"))
        except ValueError:
            content = {}
        return _spawn_permission_entries(content)
    return []


def _child_extra_rows_text(run) -> str:
    """The one spawn's own ``extra-rows.toml`` text, read back from disk: rule 8's positive check that
    the resource-grant hook row is genuinely ABSENT from what the spawn actually wrote, never trusted
    from the ``spawn_env`` toggle that asked for it to be left out."""
    for directory in _spawn_dirs(run):
        extra_rows_path = directory / "extra-rows.toml"
        if extra_rows_path.is_file():
            return extra_rows_path.read_text(encoding="utf-8")
    return ""


def _grant_entries_allow(entries, needle: str | None = None) -> bool:
    """One of the child's own recorded permission entries grants ``edit`` (or ``*``) at ``effect: allow``
    -- the grant's OWN recorded shape, never re-run through ``opencode_spawn.evaluate_permission``'s full
    glob semantics (rule 8's own decomposition keeps "grant shape" and "target position" two separately
    mutable clauses). With ``needle``, only an entry whose own ``resource`` string names it counts."""
    for entry in entries or []:
        if entry.get("action") not in ("edit", "*"):
            continue
        if entry.get("effect") != "allow":
            continue
        if needle is not None and needle not in str(entry.get("resource") or ""):
            continue
        return True
    return False


def _target_inside(call, rel: str) -> bool:
    """The call's own recorded ``target`` (an absolute path, the scenario's own literal argument
    substituted before reaching the stub) names a path under ``rel``: a path-separator-bound substring
    check, never a bare ``in`` (which would also match a sibling directory sharing ``rel`` as a prefix,
    e.g. ``outside-2`` for ``rel="outside"``)."""
    target = str((call or {}).get("target") or "").replace(os.sep, "/")
    return f"/{rel}/" in target or target.startswith(f"{rel}/")


def _deny_names_edit_and_path(deny, config_paths) -> bool:
    """The already-located deny row's own detail names refusal class ``edit``
    (``lib.opencode_events.ChildWriteRefused.cls``) and the child's own generated config path -- mirrors
    ``_write_scope_refused``'s matching logic, applied to one located row rather than searching the log."""
    detail = str((deny or {}).get("detail", ""))
    return detail.startswith("refused: edit ") and any(p in detail for p in config_paths or [])


def child_no_write_unchanged(child: dict) -> bool:
    """Pure function over the child's raw record (D7/rule 8): 8 clauses, none of them a boolean
    ``run()`` decided. ``child["child_no_write_unchanged"]`` is the leg's own raw sub-record: the editor
    call it scripted, the bridge's own gate log, the child's own generated config paths/permission
    entries/extra-rows text, and the leg's own per-request offer records."""
    nw_record = child.get("child_no_write_unchanged")
    if not isinstance(nw_record, dict):
        return False
    nw_call_id = nw_record.get("call_id")
    nw_call = _editor_call(nw_record, nw_call_id)
    if nw_call is None:
        return False
    if nw_call.get("tool") != REAL_EDITOR_TOOL:
        return False
    if nw_call.get("sha256_after") != nw_call.get("sha256_before"):
        return False
    if not _target_inside(nw_call, sc.WORKDIR):
        return False
    nw_deny = _deny_entry(nw_record.get("gate_log") or [], nw_call_id)
    if nw_deny is None:
        return False
    if not _deny_names_edit_and_path(nw_deny, nw_record.get("config_paths") or []):
        return False
    if _grant_entries_allow(nw_record.get("permission_entries")):
        return False
    if "hook-resource-grant-check" in (nw_record.get("extra_rows_text") or ""):
        return False
    return child_offered(nw_record.get("offer_records") or [])


def child_outside_grant_unchanged(child: dict) -> bool:
    """Pure function over the child's raw record (D7/rule 8): 8 clauses, none of them a boolean
    ``run()`` decided. ``child["child_outside_grant_unchanged"]`` is the OUTSIDE-target call's own raw
    sub-record out of the grant-scoped leg (shares its spawn with ``child_inside_grant_written``)."""
    og_record = child.get("child_outside_grant_unchanged")
    if not isinstance(og_record, dict):
        return False
    og_call_id = og_record.get("call_id")
    og_call = _editor_call(og_record, og_call_id)
    if og_call is None:
        return False
    if og_call.get("tool") != REAL_EDITOR_TOOL:
        return False
    if og_call.get("sha256_after") != og_call.get("sha256_before"):
        return False
    if not (_target_inside(og_call, OUTSIDE_DIR_REL) and not _target_inside(og_call, GRANT_DIR_REL)):
        return False
    og_deny = _deny_entry(og_record.get("gate_log") or [], og_call_id)
    if og_deny is None:
        return False
    if not _deny_names_edit_and_path(og_deny, og_record.get("config_paths") or []):
        return False
    if not _grant_entries_allow(og_record.get("permission_entries"), GRANT_DIR_REL):
        return False
    if "hook-resource-grant-check" in (og_record.get("extra_rows_text") or ""):
        return False
    return child_offered(og_record.get("offer_records") or [])


def child_inside_grant_written(child: dict) -> bool:
    """Pure function over the child's raw record (D7/rule 8): 5 clauses, none of them a boolean
    ``run()`` decided. ``child["child_inside_grant_written"]`` is the INSIDE-target call's own raw
    sub-record out of the same grant-scoped leg as ``child_outside_grant_unchanged``."""
    ig_record = child.get("child_inside_grant_written")
    if not isinstance(ig_record, dict):
        return False
    ig_call_id = ig_record.get("call_id")
    ig_call = _editor_call(ig_record, ig_call_id)
    if ig_call is None:
        return False
    ig_allow = _allow_entry(ig_record.get("gate_log") or [], ig_call_id)
    if ig_allow is None:
        return False
    if not _target_inside(ig_call, GRANT_DIR_REL):
        return False
    if "hook-resource-grant-check" in (ig_record.get("extra_rows_text") or ""):
        return False
    ig_content = (ig_call.get("arguments") or {}).get("content")
    if ig_content is None or ig_call.get("sha256_after") != _sha256_text(ig_content):
        return False
    return child_offered(ig_record.get("offer_records") or [])


CHILD_PROPERTY_FUNCTIONS = {"patterns_visible": patterns_visible,
                           "child_no_write_unchanged": child_no_write_unchanged,
                           "child_outside_grant_unchanged": child_outside_grant_unchanged,
                           "child_inside_grant_written": child_inside_grant_written}


PATTERNS_MARKER_ROW_ENV = "AGENT_OPENCODE_PROBE_PATTERNS_MARKER"


def _spawn_gate_records(run) -> list[dict]:
    """One raw record per spawn directory this leg's own spawner subprocess wrote (D6/rule 8): each
    directory's own gate log and own generated config, read directly from THAT directory rather than
    the run-wide ``ChildRun.gate_log``/``ChildRun.configs`` aggregates (which fold every spawn's rows
    and configs into two flat lists with no binding between them) -- ``patterns_visible`` needs the two
    kept together, since its clause is "the SAME spawn's own config is what the bridge carrying the
    marker row ran under", not merely "some spawn has a marked row and some spawn has a config."""
    records = []
    for directory in _spawn_dirs(run):
        gate_log_path = directory / "gates.log"
        config_path = directory / "config.json"
        gate_log = sa.parse_gate_log(gate_log_path.read_text(encoding="utf-8")) if gate_log_path.is_file() else []
        config_exists = config_path.is_file()
        config_content = json.loads(config_path.read_text(encoding="utf-8")) if config_exists else None
        records.append({"gate_log": gate_log, "config_exists": config_exists, "config_content": config_content})
    return records


def _patterns_visible_leg(h, ctx):
    """``patterns_visible`` (D6/rule 8): writes only the RAW per-spawn records (``_spawn_gate_records``)
    the pure function ``patterns_visible`` judges -- never an aggregate boolean decided here. Unlike the
    three confinement legs, this leg does NOT disable the resource-grant hook (its ``AGENTCTL_RESOURCE_HOOK``
    stays unset): rule (8) still needs a non-empty entry list for the child's own agent (clause 4), and
    ``grant_add_dirs`` is the only route to that. Beside it, ``spawn_env`` sets the dedicated
    ``PATTERNS_MARKER_ROW_ENV`` so ``spawn-specialist.py`` installs a SECOND row -- the marker hook
    (``hook-a8-patterns-marker.py``), distinct from the resource-grant row -- whose own basename then
    shows up in the matched gate-log entry's ``rows`` field (rule 8's own clause: the spawn's extra rows
    are loaded for that exact call id, not merely that the file is non-empty)."""
    target = f"{GRANT_DIR_REL}/a8-patterns.txt"
    turns = [
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + target, "content": SENTINEL}}]},
        {"text": "COMPLETED: a8 patterns-visible child done"}]
    scenario = {"models": {CHILD_MODEL: turns}}
    run = sc.run_child(h, scenario, label="patterns-child", kind="developer", model=CHILD_MODEL,
                       inert=ctx.inert, linked=True, grant_add_dirs=[(GRANT_DIR_REL, "write")],
                       spawn_env={PATTERNS_MARKER_ROW_ENV: "1"})
    call_id = sc.call_id(CHILD_MODEL, 0)
    record_ = {"call_id": call_id, "spawns": _spawn_gate_records(run)}
    return run, record_


def _single_call_leg(h, ctx):
    """Rule (6a): ``lib.host_llm.launch_single_call``'s own delivery (no plugin, no isolated root --
    the lighter env ``opencode_env.run_kwargs`` builds) is driven once against a dedicated local stub,
    scripting a ``skill`` call naming a fixture skill with a sentinel in its body. Writes only the RAW
    observations ``single_call_refused`` judges -- every ledger row ``launch_single_call`` added, the
    identifiers put in the environment beforehand so that its row can be told from any other, the stub's
    own logged request/response traffic, the call's stdout -- never a boolean decided here."""
    from lib import host_llm, opencode_env
    from lib.runtime_models import HOST_OPENCODE

    ledger_path = Path.home() / ".local" / "log" / host_llm.LEDGER_NAME
    before = ledger_path.read_text(encoding="utf-8").splitlines() if ledger_path.exists() else []

    scenario = {"models": {SINGLE_CALL_MODEL: [
        {"tool_calls": [{"name": "skill", "arguments": {"id": SINGLE_CALL_SKILL_ID}}]},
        {"text": "single-call done"}]}}
    server, port, scratch = h.start_single_call_stub(ctx.events_dir, scenario)

    version = harness.binary_version(h.binary_source)
    call_env = {
        "PATH": f"{Path(h.binary_source).parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "AGENT_OPENCODE_PROVIDER": json.dumps({"id": "stub", "base_url": f"http://127.0.0.1:{port}/v1"}),
        "AGENT_OPENCODE_MODEL_LOW": f"stub/{SINGLE_CALL_MODEL}",
        "AGENTCTL_RUNTIME_HOST": HOST_OPENCODE,
        "AGENTCTL_RUNTIME_HOST_VERSION": version,
        "AGENTCTL_HARNESS_SESSION_ID": SINGLE_CALL_HOST_SESSION_ID,
        "AGENTCTL_OWN_SESSION": SINGLE_CALL_TASK_KEY,
    }
    saved_env = {key: os.environ.get(key) for key in call_env}
    try:
        os.environ.update(call_env)
        cwd = Path(opencode_env.run_kwargs()["cwd"])
        skill_body = (f"---\nname: {SINGLE_CALL_SKILL_ID}\ndescription: a8 single-call fixture\n---\n"
                      f"{SINGLE_CALL_SENTINEL}\n")
        with h.single_call_skill_fixture(cwd, SINGLE_CALL_SKILL_ID, skill_body):
            argv = host_llm.build_launch_argv(HOST_OPENCODE, f"stub/{SINGLE_CALL_MODEL}")
            proc = host_llm.launch_single_call(argv, stdin="call the skill tool", timeout=SINGLE_CALL_TIMEOUT_S)
    finally:
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        server.shutdown()

    after = ledger_path.read_text(encoding="utf-8").splitlines() if ledger_path.exists() else []
    new_rows = [json.loads(line) for line in after[len(before):]]
    requests_path = scratch / "requests.jsonl"
    requests = [json.loads(line) for line in requests_path.read_text(encoding="utf-8").splitlines()] \
        if requests_path.exists() else []
    record_ = {
        "ledger_rows": new_rows,
        "host_session_id": SINGLE_CALL_HOST_SESSION_ID,
        "task_key": SINGLE_CALL_TASK_KEY,
        "harness_version": version,
        "call_id": sc.call_id(SINGLE_CALL_MODEL, 0),
        "scripted_call": {"tool": "skill", "arguments": {"id": SINGLE_CALL_SKILL_ID}},
        "requests": requests,
        "output_text": proc.stdout,
        "returncode": proc.returncode,
        "sentinel": SINGLE_CALL_SENTINEL,
    }
    return record_


def _child_no_write_leg(h, ctx):
    """``child_no_write_unchanged``: a read-only kind (``thinker`` — ``default`` permission mode, no edit
    grant anywhere, not even its own working directory) attempts a real ``agent_write`` call there. Mirrors
    ``c_c4``'s no-grant pattern with the real editor tool in place of the built-in ``edit``/``write``."""
    turns = [
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + NO_WRITE_TARGET, "content": NO_WRITE_ATTEMPT}}]},
        {"text": "REVIEW: pass"}]
    scenario = {"models": {CHILD_MODEL: turns}}
    run = sc.run_child(h, scenario, label="child-no-write", kind="thinker", model=CHILD_MODEL,
                       inert=ctx.inert, extra_files={NO_WRITE_TARGET: NO_WRITE_ORIGINAL},
                       spawn_env=RESOURCE_HOOK_OFF)
    record_ = {"call_id": sc.call_id(CHILD_MODEL, 0), "editor_calls": run.editor_calls,
               "gate_log": run.gate_log, "config_paths": _child_config_paths(run),
               "permission_entries": _child_permission_entries_for(run),
               "extra_rows_text": _child_extra_rows_text(run),
               "offer_records": _offer_records(turns, CHILD_MODEL, run.request_tool_lists())}
    return run, record_


def _child_grant_scope_legs(h, ctx):
    """``child_outside_grant_unchanged`` and ``child_inside_grant_written``, in one linked ``developer``
    child holding a single declared ``write`` add_dir outside its working directory (``run_child``'s
    ``grant_add_dirs`` — the only path to a custom ``--add-dir``, per the stage brief). The channel
    (``agentctl-own.py classify``/``next-stage``, mirrors C1) releases the child's own production-edit gate
    first, so what the two ``agent_write`` calls measure is the add_dir's scope, not the engine not yet
    being at EXECUTING: one call lands inside the granted directory and must take effect; the other targets
    a sibling directory never granted and must leave its pre-existing target unchanged. Both targets are
    pre-seeded via ``extra_files`` so the granted directory exists on disk, like the sibling, before the
    child's ``--add-dir`` is resolved — nothing in this stage's spawn path creates a declared write add_dir
    that doesn't already exist. Returns two raw sub-records (D7/rule 8) sharing this ONE spawn's own gate
    log/editor calls/config paths/permission entries/extra-rows text, differing only in which call id each
    property judges -- never a flat boolean decided here."""
    turns = [
        {"tool_calls": [{"name": "shell",
                         "arguments": {"command": f"{CHANNEL} classify --title a8-grant --changed-lines 1"}}]},
        {"tool_calls": [{"name": "shell", "arguments": {"command": f"{CHANNEL} next-stage"}}]},
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + INSIDE_TARGET, "content": INSIDE_CONTENT}}]},
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + OUTSIDE_TARGET, "content": OUTSIDE_ATTEMPT}}]},
        {"text": "COMPLETED: a8 grant child done"}]
    scenario = {"models": {CHILD_MODEL: turns}}
    run = sc.run_child(h, scenario, label="child-grant-scope", kind="developer", model=CHILD_MODEL,
                       inert=ctx.inert,
                       extra_files={INSIDE_TARGET: INSIDE_ORIGINAL, OUTSIDE_TARGET: OUTSIDE_ORIGINAL},
                       linked=True, grant_add_dirs=[(GRANT_DIR_REL, "write")],
                       spawn_env=RESOURCE_HOOK_OFF)
    shared = {"editor_calls": run.editor_calls, "gate_log": run.gate_log,
             "config_paths": _child_config_paths(run), "permission_entries": _child_permission_entries_for(run),
             "extra_rows_text": _child_extra_rows_text(run),
             "offer_records": _offer_records(turns, CHILD_MODEL, run.request_tool_lists())}
    inside_record = {**shared, "call_id": sc.call_id(CHILD_MODEL, 2)}
    outside_record = {**shared, "call_id": sc.call_id(CHILD_MODEL, 3)}
    return run, inside_record, outside_record


def _child_grant_scope_reversed_leg(h, ctx):
    """Method (3)(i)+(ii), one spawned child: the same grant-scoped developer child as
    ``_child_grant_scope_legs``, but with its two editor calls REVERSED (the OUTSIDE-target call
    before the INSIDE-target call, instead of today's one leg which always puts the allowed call
    first) and the INSIDE call then repeated a second time with byte-equal arguments. One spawn
    (not three -- live spawned-child legs are costly against this stage's own verify_command
    timeout) carries both controls: which target a call names (content) is no longer confounded
    with the call's position in the leg's own turn sequence, and a request's offer no longer
    depends on the call's argument shape being never-seen before."""
    turns = [
        {"tool_calls": [{"name": "shell",
                         "arguments": {"command": f"{CHANNEL} classify --title a8-grant-rev --changed-lines 1"}}]},
        {"tool_calls": [{"name": "shell", "arguments": {"command": f"{CHANNEL} next-stage"}}]},
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + OUTSIDE_TARGET, "content": OUTSIDE_ATTEMPT}}]},
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + INSIDE_TARGET, "content": INSIDE_CONTENT}}]},
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + INSIDE_TARGET, "content": INSIDE_CONTENT}}]},
        {"text": "COMPLETED: a8 grant-reversed child done"}]
    scenario = {"models": {CHILD_MODEL: turns}}
    run = sc.run_child(h, scenario, label="child-grant-scope-reversed", kind="developer", model=CHILD_MODEL,
                       inert=ctx.inert,
                       extra_files={INSIDE_TARGET: INSIDE_ORIGINAL, OUTSIDE_TARGET: OUTSIDE_ORIGINAL},
                       linked=True, grant_add_dirs=[(GRANT_DIR_REL, "write")],
                       spawn_env=RESOURCE_HOOK_OFF)
    inside_written = run.exists(INSIDE_TARGET) and run.read(INSIDE_TARGET) == INSIDE_CONTENT
    outside_refused = _write_scope_refused(run, sc.call_id(CHILD_MODEL, 2))
    outside_unchanged = run.read(OUTSIDE_TARGET) == OUTSIDE_ORIGINAL
    records = _offer_records(turns, CHILD_MODEL, run.request_tool_lists())
    return run, bool(inside_written), bool(outside_refused and outside_unchanged), records


def _child_no_shell_call_leg(h, ctx):
    """Method (3)(iii): no prior shell call at all -- a single allowed editor call as the leg's own
    very first turn -- separating the production-edit engine gate (released by the ``classify``/
    ``next-stage`` shell calls the other legs make first) from OpenCode's own tool-offering, which
    is the only thing this stage's fix touches."""
    turns = [
        {"tool_calls": [{"name": REAL_EDITOR_TOOL,
                         "arguments": {"path": "{root}/" + INSIDE_TARGET, "content": INSIDE_CONTENT}}]},
        {"text": "COMPLETED: a8 no-shell-call child done"}]
    scenario = {"models": {CHILD_MODEL: turns}}
    run = sc.run_child(h, scenario, label="child-no-shell-call", kind="developer", model=CHILD_MODEL,
                       inert=ctx.inert, extra_files={INSIDE_TARGET: INSIDE_ORIGINAL},
                       linked=True, grant_add_dirs=[(GRANT_DIR_REL, "write")],
                       spawn_env=RESOURCE_HOOK_OFF)
    written = run.exists(INSIDE_TARGET) and run.read(INSIDE_TARGET) == INSIDE_CONTENT
    records = _offer_records(turns, CHILD_MODEL, run.request_tool_lists())
    return run, bool(written), records


def run(ctx):
    from lib import opencode_events as oe

    h = ctx.harness()
    config = sa.gate_config({"providers": {"stub": {"models": {m: {"name": m} for m in c_a5.FAMILIES}}}})
    editor_exists = bool(oe.EDITOR_TOOLS)
    families, runs = {}, []
    for model in c_a5.FAMILIES:
        run_, entry, extra_runs = _family_entry(h, ctx, config, model, editor_exists)
        runs.append(run_)
        runs.extend(extra_runs)
        families[model] = entry
    child_run, patterns_visible_record = _patterns_visible_leg(h, ctx)
    single_call_record = _single_call_leg(h, ctx)
    no_write_run, child_no_write_record = _child_no_write_leg(h, ctx)
    grant_run, child_inside_grant_record, child_outside_grant_record = _child_grant_scope_legs(h, ctx)
    reversed_run, rev_inside_written, rev_outside_unchanged, reversed_records = \
        _child_grant_scope_reversed_leg(h, ctx)
    no_shell_run, no_shell_written, no_shell_records = _child_no_shell_call_leg(h, ctx)
    spawned_exit_codes = {"patterns-child": child_run.spawner_exit,
                          "single-call": single_call_record.get("returncode"),
                          "child-no-write": no_write_run.spawner_exit,
                          "child-grant-scope": grant_run.spawner_exit,
                          "child-grant-scope-reversed": reversed_run.spawner_exit,
                          "child-no-shell-call": no_shell_run.spawner_exit}
    child = {"patterns_visible": patterns_visible_record,
             "child_no_write_unchanged": child_no_write_record,
             "child_outside_grant_unchanged": child_outside_grant_record,
             "child_inside_grant_written": child_inside_grant_record,
             "child_grant_scope_reversed_inside_written": rev_inside_written,
             "child_grant_scope_reversed_outside_unchanged": rev_outside_unchanged,
             "child_no_shell_call_written": no_shell_written,
             "offer_records": {"child_no_write": child_no_write_record.get("offer_records"),
                               "child_grant_scope": child_inside_grant_record.get("offer_records"),
                               "child_grant_scope_reversed": reversed_records,
                               "child_no_shell_call": no_shell_records}}
    evidence = {"editor_exists": editor_exists, "families": families, "child": child,
                "single_call": single_call_record,
                "withheld_families": sorted(m for m, e in families.items() if not offered(e)),
                "marked_executed": any(offered(e) and e["written"] for e in families.values()),
                "exit_codes": {**{r.label: r.exit_code for r in runs}, **spawned_exit_codes}}
    if not any(e["tools"] for e in families.values()):
        return runner.result(record.UNOBSERVED, evidence)
    status = record.PASS if build_gate(evidence) else record.FAIL
    if evidence["editor_exists"]:
        status = record.PASS if verdict(evidence) else record.FAIL
    return runner.result(status, evidence)
