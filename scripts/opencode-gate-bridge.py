"""Bridge from OpenCode hook events to Core's rules and to its unchanged Claude-shaped hook scripts.

    opencode-gate-bridge.py event <name>          one OpenCode hook input (JSON) on stdin, one verdict on stdout
    opencode-gate-bridge.py replay --event E --payload FILE [--layer-root DIR]...
    opencode-gate-bridge.py credential-paths      the credential path list, as one JSON list
    opencode-gate-bridge.py idle-cap              the cap on idle continues of one session
    opencode-gate-bridge.py editor-write          a gated editor call (JSON {tool, input, cwd} on stdin) performs
                                                   its write, re-checked exactly as the before-hook checked it;
                                                   prints {"filePath": ...} on stdout

``event`` answers ``{"decision": "allow"|"deny", "reason": ..., "script": ..., "context": [...], "digest": ...}``
and exits 0; it exits 2 with ``missing-script: <path>`` or the error text when it cannot decide, and the shim
then refuses a tool call rather than let it pass. A hook's deny reads ``deny: <script> <reason>``; a refusal the
bridge makes itself reads ``refused: <class> <detail>`` (``oe.REFUSAL_CLASSES``): a tool nobody classified, an
argument nobody classified, ``patch``, a path in a form OpenCode's resolver was not recorded to handle, an unknown
session directory, a session started without ``OPENCODE_DISABLE_PROJECT_CONFIG``, a write into the session's own
config directory or the integration directory, a rows snapshot that is missing or changed, or a gated editor call
in a child session at a path its own ``edit`` permission entries do not allow.

The event ``session.text.ended`` decides nothing: it appends the assistant text to the shadow transcript (once for
a message id and part ordinal), runs no row and needs no rows snapshot. So does ``tool.refused``, which the shim
sends for a call it refused itself or whose verdict failed: it makes sure the transcript holds that call, with no
input, so a text before it is not taken for the text a turn ended with.

The rows are the Core parity table's, plus each non-home layer root's, plus the table-shaped file named by
``AGENT_GATE_EXTRA_ROWS``, read once at the session's first event into a snapshot; the answer's ``digest`` names
it and the shim sends it back with every later event (``rowsDigest``). A parity table without a PreToolUse row
for the OpenCode host is an error (exit 2), not an allow-all.

Three Core rows (``lib/opencode_rules.py``, ``RULE_OF_HOOK``) are not given a Claude payload: the bridge asks
their rule about OpenCode's own event through ``opencode-rule.py``, and reports the answer under the name of the
hook. What the end-of-turn rule asks about the turn is kept in ``lib/opencode_turn.py``.

Plugin shim, rows and combination: ``lib/opencode_events.py``.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# The shim starts this script with ``-I``, which leaves the script directory off ``sys.path``. Appended, so
# the standard library and the installed packages win over a module of the same name in this directory.
sys.path.append(str(Path(__file__).resolve().parent))
from lib import config_root, opencode_events as oe, opencode_rules, opencode_turn  # noqa: E402
from lib.opencode_events import editor_file_unchanged  # noqa: E402

REFUSING_EVENTS = ("tool.execute.before", "session.prompt")


def _default_layer_roots(cwd: str) -> list[Path]:
    roots = [config_root.agent_home()]
    project = Path(cwd) / ".claude"
    if project.is_dir():
        roots.append(project)
    return roots


def _read_json(source) -> dict:
    data = json.loads(source.read())
    if not isinstance(data, dict):
        raise ValueError("the event input must be a JSON object")
    return data


def _asked_directly(rows: list[oe.Row], data: dict, session: str,
                    transcript: Path | None) -> dict[oe.Row, tuple[str, dict]]:
    """The rows of Core whose rule is asked without its hook file, each with the rule and the rule's event. A
    layer's row runs its own script, whatever that script is called."""
    asked = {}
    for row in rows:
        rule = opencode_rules.RULE_OF_HOOK.get(os.path.basename(row.script)) if row.origin == "core" else None
        if rule is not None:
            turn = opencode_turn.read(opencode_turn.record_path(transcript)) if transcript is not None else None
            asked[row] = (rule, opencode_rules.dump(opencode_rules.rule_event(rule, data, session, turn)))
    return asked


def _decide_call(event: str, data: dict, rows: list[oe.Row], plugin: frozenset[str], transcript: Path | None,
                 environ=None, declared: dict | None = None, rules_through_hooks: bool = False) -> oe.Decision:
    directory = data.get("cwd") or ""
    declared = oe.declared_config(environ) if declared is None else declared
    servers = frozenset(declared["mcp_servers"])
    if not directory:
        if event == "tool.execute.before":
            oe.classify_tool(str(data.get("tool") or ""), plugin, servers)
            raise oe.UnknownDirectory("the directory the session runs in is unknown, so no path or command "
                                      "can be placed")
        if event == "tool.execute.after":
            return oe.Decision()
    payload = oe.build_payload(event, data, transcript_path=transcript or Path("/dev/null"), plugin=plugin,
                               environ=environ, servers=servers, directory=directory, declared=declared,
                               row_scripts=[row.script for row in rows])
    if transcript is not None:
        # before the transcript: if only one of the two is written, the turn must not look complete without the event
        opencode_turn.note(opencode_turn.record_path(transcript), event, data)
        oe.append_transcript(transcript, oe.transcript_records(event, {**data, "cwd": directory},
                                                                payload["session_id"], plugin=plugin,
                                                                servers=servers))
    matched = oe.rows_for(rows, payload["hook_event_name"], payload.get("tool_name"))
    direct = {} if rules_through_hooks else _asked_directly(matched, {**data, "cwd": directory},
                                                            payload["session_id"], transcript)
    decision = oe.run_rows(matched, payload, direct)
    decision.rows = [os.path.basename(row.script) for row in matched]
    if decision.deny and event == "tool.execute.before" and transcript is not None:
        opencode_turn.forget_call(opencode_turn.record_path(transcript), data.get("id"))
        oe.redact_transcript_call(transcript, data.get("id"))
    if event == "experimental.idle" and not decision.deny and transcript is not None:
        # after the rows: a Stop row reads the turn it ends as the open one, as on Claude Code
        oe.append_transcript(transcript, [oe.turn_end_record(payload["session_id"], directory)])
    return decision


def _decide(event: str, data: dict, rows: list[oe.Row], plugin: frozenset[str], roots: list[Path],
            transcript: Path | None, environ=None, declared: dict | None = None,
            rules_through_hooks: bool = False) -> oe.Decision:
    if event == "tool.execute.before":
        oe.require_pretool_rows(rows)
    try:
        decision = _decide_call(event, data, rows, plugin, transcript, environ, declared, rules_through_hooks)
    except oe.UnshowableCall as error:
        if event in REFUSING_EVENTS:
            return oe.refusal(error.cls, str(error))
        return oe.Decision()
    if decision.deny and event in REFUSING_EVENTS:
        decision.reason = oe.hook_deny_reason(decision.script, decision.reason)
    if event == "session.created":
        from lib import hook_parity

        decision.context += hook_parity.start_notice(roots)
    return decision


def _output(decision: oe.Decision, digest: str | None) -> dict:
    return {"decision": "deny" if decision.deny else "allow", "reason": decision.reason,
            "script": decision.script, "context": decision.context, "digest": digest, "rows": decision.rows}


def bridge_event(name: str, data: dict, roots: list[Path], *, environ=None, rules_through_hooks: bool = False) -> dict:
    """The verdict of one event of a session. ``data["rowsDigest"]`` is the digest of the session's rows snapshot
    the shim holds; without it the snapshot is built from the sources and replaces the stored one.
    ``rules_through_hooks`` runs the hook file of every row, also where the rule can be asked directly; it is
    for comparing the two and no session sets it."""
    env = os.environ if environ is None else environ
    data = dict(data)
    digest = data.pop("rowsDigest", None)
    session = oe.payload_session_id(data.get("sessionID") or "", env)
    transcript = oe.shadow_transcript_path(oe.integration_dir(), session) if session else None
    if name == oe.TEXT_EVENT:
        if transcript is not None:
            records = oe.transcript_records(name, data, session)
            # a restarted OpenCode announces the texts of earlier turns again
            if oe.not_in_transcript(transcript, records, oe.TEXT_KEY):
                opencode_turn.note(opencode_turn.record_path(transcript), name, data)
            oe.append_transcript(transcript, records, once_by=oe.TEXT_KEY)
        return _output(oe.Decision(), digest)
    if name == oe.REFUSED_EVENT:
        if transcript is not None:
            opencode_turn.forget_call(opencode_turn.record_path(transcript), data.get("id"))
            if not oe.redact_transcript_call(transcript, data.get("id")):
                oe.append_transcript(transcript, oe.transcript_records(name, data, session))
        return _output(oe.Decision(), digest)
    try:
        if name in REFUSING_EVENTS:
            oe.require_project_config_off(env)
        snapshot = oe.rows_snapshot(oe.integration_dir(), data.get("sessionID") or session, digest, lambda: roots,
                                    env.get(oe.EXTRA_ROWS_ENV), env)
    except oe.UnshowableCall as error:
        if name in REFUSING_EVENTS:
            return _output(oe.refusal(error.cls, str(error)), digest)
        return _output(oe.Decision(), digest)
    return _output(_decide(name, data, snapshot.rows, snapshot.plugin_tools, roots, transcript, env,
                           snapshot.declared, rules_through_hooks), snapshot.digest)


def cmd_event(args) -> int:
    data = _read_json(sys.stdin)
    roots = [Path(r) for r in args.layer_root] or _default_layer_roots(data.get("cwd") or os.getcwd())
    try:
        output = bridge_event(args.name, data, roots)
    except oe.MissingScript as error:
        print(f"missing-script: {error.path}", file=sys.stderr)
        return 2
    print(json.dumps(output))
    return 0


def cmd_replay(args) -> int:
    with open(args.payload, encoding="utf-8") as handle:
        data = _read_json(handle)
    extra = os.environ.get(oe.EXTRA_ROWS_ENV)
    roots = [Path(r) for r in args.layer_root]
    try:
        decision = _decide(args.event, data, oe.load_rows(roots, extra), oe.declared_plugin_tools(extra), roots, None)
    except oe.MissingScript as error:
        print(f"missing-script: {error.path}")
        return 2
    if decision.deny:
        print(decision.reason if decision.cls else oe.hook_deny_reason(decision.script, decision.reason))
        return 1
    return 0


def cmd_editor_write(args) -> int:
    data = _read_json(sys.stdin)
    directory = data.get("cwd") or ""
    environ = os.environ
    plugin_paths = oe.declared_config(environ)["plugin_paths"]
    prepared = oe.prepare_editor_write(data.get("tool") or "", data.get("input") or {}, directory, environ,
                                       plugin_paths=plugin_paths)
    if not editor_file_unchanged(prepared["tool_input"]["file_path"], prepared["snapshot"]):
        raise oe.EditorFileChanged(f"{prepared['tool_input']['file_path']} changed since it was judged")
    result = oe.apply_editor_write(prepared)
    print(json.dumps(result))
    return 0


def cmd_credential_paths(args) -> int:
    home = config_root.agent_home()
    paths = oe.credential_paths(oe.integration_dir(), home, oe.configured_credential_file(home))
    print(json.dumps([str(p) for p in paths]))
    return 0


def cmd_idle_cap(args) -> int:
    print(json.dumps(oe.IDLE_MAX_CONTINUES))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    event = sub.add_parser("event")
    event.add_argument("name", choices=sorted([*oe.EVENT_OF, oe.TEXT_EVENT, oe.REFUSED_EVENT]))
    event.add_argument("--layer-root", action="append", default=[])
    event.set_defaults(func=cmd_event)
    replay = sub.add_parser("replay")
    replay.add_argument("--event", required=True, choices=sorted(oe.EVENT_OF))
    replay.add_argument("--payload", required=True)
    replay.add_argument("--layer-root", action="append", default=[])
    replay.set_defaults(func=cmd_replay)
    sub.add_parser("credential-paths").set_defaults(func=cmd_credential_paths)
    sub.add_parser("idle-cap").set_defaults(func=cmd_idle_cap)
    sub.add_parser("editor-write").set_defaults(func=cmd_editor_write)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as error:  # the shim must see a failure, never an empty allow
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
