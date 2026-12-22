"""Pytest plugin that installs one named mutation on the plan-dashboard data layer.

Load it with ``-p plan_dashboard_mutations`` and name the mutation in
``PLAN_DASHBOARD_MUTATION``; unset or empty installs none. Each mutation wraps a public
function of the module and breaks one property the tests are meant to pin, so a mutation
that leaves the suite green is a test gap. Later dashboard stages add rows to MUTATIONS.
TUI_MUTATIONS is the console view's family: it is looked up by name next to MUTATIONS but its rows
are killed by ``test_plan_dashboard_tui.py`` (and, for the row that targets ``tui_app``, by the
textual pilot file), not by the model tests. WEB_MUTATIONS is the web page's family, killed by
``test_plan_dashboard_web.py``. WEB_PAGE_MUTATIONS is the page's own family, byte substitutions in
what ``web.page_bytes`` returns, killed by ``test_plan_dashboard_web_dom.py``. PUBLISH_MUTATIONS is the status digest's family, killed by
``test_plan_dashboard_publish.py``. ATTENTION_MUTATIONS is the attention overlay's and the session
locator's family, killed by ``test_plan_dashboard_attention.py``.

``test_plan_dashboard_mutation_catalogue.py`` runs every MUTATIONS row in a subprocess and asserts
the model tests go red, every other TUI_MUTATIONS row likewise against the console tests, and the
``tui_app`` row against the pilot file where textual is importable; to add a mutation, add a row
here and its exact detector to KILLERS. By hand:
``PLAN_DASHBOARD_MUTATION=<name> PYTHONPATH=scripts/tests:scripts python3 -m pytest -q -rf
-p no:cacheprovider -p plan_dashboard_mutations scripts/tests/test_plan_dashboard_model.py``.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import fcntl
import importlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

ENV = "PLAN_DASHBOARD_MUTATION"
MODEL = "plan_dashboard.model"
applied: str | None = None


def _walk(items, visit):
    for item in items:
        visit(item)
        _walk(item.get("children", []), visit)
    return items


def _with_kwargs(**changes):
    def wrap(original):
        def mutated(*args, **kwargs):
            return original(*args, **{**kwargs, **changes})
        return mutated
    return wrap


def _collect_then(effect):
    def wrap(original):
        def mutated(state_root, *args, **kwargs):
            result = original(state_root, *args, **kwargs)
            effect(Path(state_root))
            return result
        return mutated
    return wrap


def _drops_unreadable(original):
    def mutated(*args, **kwargs):
        snapshot = original(*args, **kwargs)
        snapshot["tasks"] = [t for t in snapshot["tasks"] if t.get("readable", True)]
        return snapshot
    return mutated


def _touch_state_file(root: Path) -> None:
    (root / ".touched").write_text("x", encoding="utf-8")


def _lock_state_dir(root: Path) -> None:
    fd = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
    finally:
        os.close(fd)


def _detail_writes(original):
    def mutated(state_root, *args, **kwargs):
        result = original(state_root, *args, **kwargs)
        (Path(state_root) / ".detail-touched").write_text("x", encoding="utf-8")
        return result
    return mutated


def _attribution_by_time(original):
    def mutated(row, *args, **kwargs):
        return original({**row, "stage_index": None, "review_pair": None}, *args, **kwargs)
    return mutated


def _estimate_unflagged(original):
    def mutated(*args, **kwargs):
        def clear(item):
            item["estimate"] = {key: False for key in item["estimate"]}
        return _walk(original(*args, **kwargs), clear)
    return mutated


def _root_missing_zero(original):
    def mutated(*args, **kwargs):
        def zero(item):
            if item.get("root_cost_usd") is None:
                item["root_cost_usd"] = 0
        return _walk(original(*args, **kwargs), zero)
    return mutated


def _transcript_reread(original):
    def mutated(*args, **kwargs):
        importlib.import_module(MODEL).clear_cache()
        return original(*args, **kwargs)
    return mutated


def _open_window_now(original):
    def mutated(*args, **kwargs):
        now = dt.datetime.now(dt.timezone.utc)

        def close(item):
            if item.get("start") and item.get("end") is None:
                item["end"] = now.isoformat(timespec="seconds")
                start = dt.datetime.fromisoformat(item["start"])
                item["wall_clock_s"] = (now - start).total_seconds()
        return _walk(original(*args, **kwargs), close)
    return mutated


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def locked(self):
        return False


def _cache_unlocked(original):
    def mutated(*args, **kwargs):
        model = importlib.import_module(MODEL)
        real = model.CACHE_LOCK
        model.CACHE_LOCK = _NoLock()
        try:
            return original(*args, **kwargs)
        finally:
            model.CACHE_LOCK = real
    return mutated


def _single_read(original):
    return _one_read


def _one_read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    return (data, None) if isinstance(data, dict) else (None, "not a JSON object")


def _retry_without_pause(original):
    def mutated(*args, **kwargs):
        model = importlib.import_module(MODEL)
        real = model.RETRY_PAUSE_S
        model.RETRY_PAUSE_S = 0
        try:
            return original(*args, **kwargs)
        finally:
            model.RETRY_PAUSE_S = real
    return mutated


def _sidecar_kept(original):
    def mutated(*args, **kwargs):
        return False
    return mutated


def _foreign_session_rows(original):
    def mutated(ledger, session_id, plan_path):
        own = original(ledger, session_id, plan_path)
        return own + [r for owner, rows in ledger["by_session"].items() if owner != session_id for r in rows]
    return mutated


def _foreign_plan_rows(original):
    def mutated(ledger, session_id, plan_path):
        own = original(ledger, session_id, plan_path)
        return own + [r for plan, rows in ledger["by_plan"].items() if plan != plan_path for r in rows]
    return mutated


def _root_before_first_kept(original):
    def mutated(windows, usage_rows, events, resolved):
        earliest = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
        return original(windows, usage_rows, [(earliest, {})] + list(events), resolved)
    return mutated


def _root_after_resolve_kept(original):
    def mutated(windows, usage_rows, events, resolved):
        return original(windows, usage_rows, events, False)
    return mutated


def _nested_spawn_zero(original):
    def mutated(*args, **kwargs):
        def zero(item):
            for child in item["children"]:
                child["spawn_cost_usd"] = 0
                child["spawn_count"] = 0
        return _walk(original(*args, **kwargs), zero)
    return mutated


MUTATIONS = {
    "model-ignores-window": (MODEL, "collect", _with_kwargs(window_hours=10**7)),
    "model-ignores-selection": (MODEL, "collect", _with_kwargs(include_all=True)),
    "model-writes-state": (MODEL, "collect", _collect_then(_touch_state_file)),
    "model-locks": (MODEL, "collect", _collect_then(_lock_state_dir)),
    "model-drops-unreadable": (MODEL, "collect", _drops_unreadable),
    "model-lists-children": (MODEL, "_listed_stems",
                             lambda _original: lambda _summaries, wanted, _pinned, _all: set(wanted)),
    "model-lists-unlinked-spawns": (MODEL, "_is_unlinked_spawn", lambda _original: lambda _row: False),
    "model-all-hides-unlinked-spawns": (MODEL, "_listed_stems",
                                        lambda original: lambda rows, wanted, pinned, _all: original(rows, wanted, pinned, False)),
    "model-windows-keep-idle": (MODEL, "_qualifies_alone", lambda original: lambda state, row, _windowed: original(state, row, None)),
    "model-windows-unknown-hide-idle": (MODEL, "_qualifies_alone", lambda original: lambda state, row, _windowed: original(state, row, set())),
    "model-detail-writes": (MODEL, "detail", _detail_writes),
    "model-attribution-by-time": (MODEL, "attribute_spawn", _attribution_by_time),
    "model-estimate-unflagged": (MODEL, "phases", _estimate_unflagged),
    "model-root-missing-zero": (MODEL, "phases", _root_missing_zero),
    "model-transcript-reread": (MODEL, "transcript_usage", _transcript_reread),
    "model-open-window-now": (MODEL, "phases", _open_window_now),
    "model-cache-unlocked": (MODEL, "detail", _cache_unlocked),
    "model-retry-single-read": (MODEL, "_read_state", _single_read),
    "model-retry-without-pause": (MODEL, "_read_state", _retry_without_pause),
    "model-sidecar-kept": (MODEL, "_is_sidecar", _sidecar_kept),
    "model-ledger-foreign-session": (MODEL, "_owned_spawn_rows", _foreign_session_rows),
    "model-ledger-foreign-plan": (MODEL, "_owned_spawn_rows", _foreign_plan_rows),
    "model-root-before-first-kept": (MODEL, "_slice_root", _root_before_first_kept),
    "model-root-after-resolve-kept": (MODEL, "_slice_root", _root_after_resolve_kept),
    "model-child-reads-parent-transcript": (MODEL, "_transcript_paths", _with_kwargs(linked_child=False)),
    "model-nested-spawn-zero": (MODEL, "phases", _nested_spawn_zero),
}


def _overview_blank(original):
    def mutated(*args, **kwargs):
        return [{**row, "cells": ("",) * len(row["cells"])} for row in original(*args, **kwargs)]
    return mutated


def _keys_ignored(original):
    def mutated(view, key):
        return view
    return mutated


def _since_real_clock(original):
    def mutated(now, moment):
        return original(dt.datetime.now(dt.timezone.utc), moment)
    return mutated


def _estimate_prefix_dropped(original):
    def mutated(value, estimate, partial=False):
        return original(value, False, False)
    return mutated


def _importers_blind(original):
    def mutated(paths):
        return []
    return mutated


def _refresh_never(original):
    def mutated(app):
        return None
    return mutated


def _tree_expanded(original):
    def mutated(tree, *args, **kwargs):
        result = original(tree, *args, **kwargs)
        tree.root.expand_all()
        return result
    return mutated


def _tree_state_forgotten(original):
    def mutated(tree, nodes, expanded, cursor):
        return original(tree, nodes, frozenset(), ())
    return mutated


def _state_kept_across_tasks(original):
    def mutated(state, task):
        return state
    return mutated


def _every_key_global(original):
    def mutated(app, action, parameters):
        return True
    return mutated


def _nothing(original):
    def mutated(*args, **kwargs):
        return None
    return mutated


TUI = "plan_dashboard.tui"
TUI_APP = "plan_dashboard.tui_app"
SUPPORT = "plan_dashboard_support"
TUI_MUTATIONS = {
    "tui-overview-blank": (TUI, "overview_rows", _overview_blank),
    "tui-keys-ignored": (TUI, "handle_key", _keys_ignored),
    "tui-ignores-now": (TUI, "_since", _since_real_clock),
    "tui-writes-state": (TUI, "once", _collect_then(_touch_state_file)),
    "tui-estimate-unmarked": (TUI, "fmt_value", _estimate_prefix_dropped),
    "tui-confinement-blind": (SUPPORT, "textual_importers", _importers_blind),
    "tui-app-no-refresh": (TUI_APP, "refresh_if_due", _refresh_never),
    "tui-app-tree-expanded": (TUI_APP, "fill_tree", _tree_expanded),
    "tui-app-detail-keys-swallowed": (TUI_APP, "route_key", _every_key_global),
    "tui-app-tree-state-forgotten": (TUI_APP, "fill_tree", _tree_state_forgotten),
    "tui-app-detail-unfocused": (TUI_APP, "focus_for", _nothing),
    "tui-app-expand-global": (TUI_APP, "tree_state_for", _state_kept_across_tasks),
}


def _always(value):
    def wrap(original):
        def mutated(*args, **kwargs):
            return value
        return mutated
    return wrap


def _post_answers_ok(original):
    def mutated(*args, **kwargs):
        handler = original(*args, **kwargs)

        def do_POST(self):
            self._send(200, "text/plain; charset=utf-8", b"ok\n")
        handler.do_POST = do_POST
        return handler
    return mutated


def _touch_then_serve(original):
    def mutated(state_root, *args, **kwargs):
        _touch_state_file(Path(state_root))
        return original(state_root, *args, **kwargs)
    return mutated


def _head_streams(original):
    def mutated(*args, **kwargs):
        handler = original(*args, **kwargs)
        events = handler._events

        def _events(self):
            self.command = "GET"
            return events(self)
        handler._events = _events
        return handler
    return mutated


WEB = "plan_dashboard.web"
WEB_MUTATIONS = {
    "web-host-open": (WEB, "host_allowed", _always(True)),
    "web-bind-open": (WEB, "check_bind", _always(None)),
    "web-method-open": (WEB, "make_handler", _post_answers_ok),
    "web-events-every-tick": (WEB, "event_due", _always(True)),
    "web-writes-state": (WEB, "serve", _touch_then_serve),
    "web-head-streams": (WEB, "make_handler", _head_streams),
}


def _page_edit(target, replacement, *, count=1):
    """Substitute ``replacement`` for ``target`` in the page bytes; the page must hold exactly
    ``count`` occurrences of ``target`` when the plugin loads, so a rewritten page cannot leave
    the mutation a silent no-op."""
    def wrap(original):
        found = original().decode("utf-8").count(target)
        if found != count:
            raise pytest.UsageError(f"page mutation target {target!r} occurs {found} times, expected {count}")

        def mutated():
            return original().decode("utf-8").replace(target, replacement).encode("utf-8")
        return mutated
    return wrap


def _page_edits(*edits):
    """Several ``_page_edit`` substitutions applied as one mutation."""
    def wrap(original):
        for target, replacement in edits:
            original = _page_edit(target, replacement)(original)
        return original
    return wrap


_THEME_PROPERTIES = ("text", "text-dim", "text-ok", "text-warn", "text-bad", "text-accent", "bg", "bg-panel",
                     "bg-hover", "bg-selected", "bg-live-active", "bg-live-idle", "bg-live-stale", "bg-live-resolved",
                     "bg-live-stub", "bg-wait-choice", "bg-wait-permission", "bg-wait-idle", "line")
ONE_COLOUR_FOR_EVERY_THEME_PROPERTY = (
    ":root, :root:root { " + " ".join(f"--{name}: #808080 !important;" for name in _THEME_PROPERTIES) + " }\n")

WEB_PAGE_MUTATIONS = {
    "web-detail-offscreen": (WEB, "page_bytes", _page_edit("#detail { position: fixed;", "#detail { position: static;")),
    "web-row-click-dead": (WEB, "page_bytes", _page_edit('tr.addEventListener("click",', 'tr.addEventListener("x-click",')),
    "web-task-name-dropped": (WEB, "page_bytes", _page_edit("[task.task_id || NO_VALUE, waitMark", "[NO_VALUE, waitMark")),
    "web-detail-no-close": (WEB, "page_bytes", _page_edit("function closeDetail() {", "function closeDetail() { return;")),
    "web-colours-absent": (WEB, "page_bytes", _page_edit("</style>", ONE_COLOUR_FOR_EVERY_THEME_PROPERTY + "</style>")),
    "web-contrast-low": (WEB, "page_bytes", _page_edit("--text-dim: #a5b0bd", "--text-dim: #1c2330")),
    "web-detail-unscrollable": (WEB, "page_bytes", _page_edit("max-height: calc(100vh - 2rem); overflow-y: auto;", "")),
}


def _stop_after_one_pass(original):
    def mutated(*args, **kwargs):
        calls = []
        kwargs["stop"] = lambda: calls.append(1) or len(calls) > 2
        return original(*args, **kwargs)
    return mutated


def _health_unstubbed(original):
    def mutated(*args, **kwargs):
        return contextlib.nullcontext()
    return mutated


PUBLISH = "plan_dashboard.publish"
PUBLISH_MUTATIONS = {
    "publish-no-cap": (PUBLISH, "should_send", _with_kwargs(min_interval_s=0)),
    "publish-always-send": (PUBLISH, "should_send", _always(True)),
    "publish-watch-once": (PUBLISH, "watch", _stop_after_one_pass),
    "publish-writes-state": (PUBLISH, "run_once", _collect_then(_touch_state_file)),
    "publish-health-net-open": (PUBLISH, "network_blocked", _health_unstubbed),
    "publish-no-lock": (PUBLISH, "single_instance", _health_unstubbed),
    "publish-attempt-unrecorded": (PUBLISH, "record_attempt", _always(None)),
}


def _tail_without_pending(original):
    def mutated(tail, permission):
        if tail is not None:
            tail = copy.copy(tail)
            tail.pending = {}
        return original(tail, permission)
    return mutated


def _permission_first(original):
    def mutated(tail, permission):
        if tail is not None and permission:
            return "permission", tail.last_ts
        return original(tail, permission)
    return mutated


def _missing_transcript_reads_none(original):
    def mutated(tail, permission):
        return ("none", None) if tail is None else original(tail, permission)
    return mutated


def _idle_never(original):
    def mutated(tail, permission):
        waiting, since = original(tail, permission)
        return ("none" if waiting == "idle" else waiting), since
    return mutated


def _bind_first_found(original):
    def mutated(engine_session, locator, transcripts_root, index=None, transcripts=None):
        attention = importlib.import_module(ATTENTION)
        bound = importlib.import_module("lib.engine_session_binding").harness_sessions_driving(engine_session)
        for candidate in dict.fromkeys([engine_session, *bound]):
            path = attention.find_transcript(candidate, locator, transcripts_root, transcripts)
            if path is not None:
                return candidate, path, bound
        return (max(bound) if bound else None), None, bound
    return mutated


def _chat_never_cut(original):
    def mutated(role, text, tool):
        return {"role": role, "text": text, "tool": tool, "cut": False}
    return mutated


def _question_is_whole_input(original):
    def mutated(tool_input):
        return json.dumps(tool_input)
    return mutated


def _reread_always(original):
    def mutated(path):
        importlib.import_module(ATTENTION)._CACHE.clear()
        return original(path)
    return mutated


def _rows_ignore_binding(original):
    def mutated(engine_sessions, locator, transcripts_root):
        overlays, _ = original(engine_sessions, locator, transcripts_root)
        _, every_session = original([], locator, transcripts_root)
        return overlays, every_session
    return mutated


def _digest_moves(original):
    def mutated(overlays, sessions):
        return original(overlays, sessions) + str(time.monotonic_ns())
    return mutated


def _outside_root_opened(original):
    def mutated(harness_session, locator, transcripts_root, transcripts=None):
        found = original(harness_session, locator, transcripts_root, transcripts)
        if found is None and transcripts_root is not None:
            config_root = importlib.import_module("lib.config_root")
            name = config_root.sanitize_session_id(harness_session)
            return next(iter(config_root.iter_transcripts(f"*/{name}.jsonl")), None)
        return found
    return mutated


def _binding_rescan_per_task(original):
    def mutated(engine_session, locator, transcripts_root, index=None, transcripts=None):
        return original(engine_session, locator, transcripts_root, None, transcripts)
    return mutated


def _transcript_glob_per_task(original):
    def mutated(engine_session, locator, transcripts_root, index=None, transcripts=None):
        return original(engine_session, locator, transcripts_root, index, None)
    return mutated


def _permission_every_tail(original):
    def mutated(tail):
        return tail is not None
    return mutated


def _jump_through_shell(original):
    def mutated(argv):
        return subprocess.run(argv, shell=True, timeout=5, capture_output=True, text=True)
    return mutated


def _waiting_always_none(original):
    def mutated(tail, permission):
        waiting, since = original(tail, permission)
        return ("none" if waiting else None), since
    return mutated


def _content_items(entry):
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return content if isinstance(content, list) else []


def _thinking_kept(original):
    def mutated(tail, entry):
        entry = copy.deepcopy(entry)
        for item in _content_items(entry):
            if isinstance(item, dict) and item.get("type") == "thinking":
                item["type"], item["text"] = "text", item.get("thinking", "")
        return original(tail, entry)
    return mutated


def _tool_result_kept(original):
    def mutated(tail, entry):
        original(tail, entry)
        attention = importlib.import_module(ATTENTION)
        for item in _content_items(entry):
            if isinstance(item, dict) and item.get("type") == "tool_result":
                tail.chat.append(attention.chat_entry("user", str(item.get("content")), None))
    return mutated


def _chat_unbounded(original):
    def mutated(path):
        attention = importlib.import_module(ATTENTION)
        attention.CHAT_MAX_ENTRIES = attention.CHAT_TEXT_MAX = 10**9
        return original(path)
    return mutated


def _overlay_writes_state(original):
    def mutated(engine_sessions, locator, transcripts_root):
        result = original(engine_sessions, locator, transcripts_root)
        if transcripts_root is not None:
            _touch_state_file(Path(transcripts_root))
        return result
    return mutated


def _jump_lets_timeout_through(original):
    def mutated(target, *, runner=None):
        return (runner or importlib.import_module(LOCATE)._run)(list(target["argv"]))
    return mutated


ATTENTION = "plan_dashboard.attention"
LOCATE = "plan_dashboard.locate"
ATTENTION_MUTATIONS = {
    "attention-waiting-none": (ATTENTION, "waiting_state", _waiting_always_none),
    "attention-precedence-swapped": (ATTENTION, "waiting_state", _permission_first),
    "chat-thinking-leak": (ATTENTION, "_apply", _thinking_kept),
    "chat-tool-result-leak": (ATTENTION, "_apply", _tool_result_kept),
    "chat-unbounded": (ATTENTION, "read_tail", _chat_unbounded),
    "attention-writes-state": (ATTENTION, "collect", _overlay_writes_state),
    "attention-reread": (ATTENTION, "read_tail", _reread_always),
    "attention-event-every-tick": ("plan_dashboard.web", "event_due", _always(True)),
    "locator-ignored": (LOCATE, "permission_wait", _always(None)),
    "locator-health-net-open": (LOCATE, "health_stubbed", _health_unstubbed),
    "locator-jump-raises": (LOCATE, "jump", _jump_lets_timeout_through),
    "sessions-unbound-dropped": (LOCATE, "sessions", _always([])),
    "sessions-bound-twice": (ATTENTION, "collect", _rows_ignore_binding),
    "chat-ask-question-dropped": (ATTENTION, "question_text", _always("")),
    "attention-choice-ignored": (ATTENTION, "waiting_state", _tail_without_pending),
    "attention-no-transcript-reads-none": (ATTENTION, "waiting_state", _missing_transcript_reads_none),
    "attention-idle-never": (ATTENTION, "waiting_state", _idle_never),
    "attention-bindings-ignored": ("lib.engine_session_binding", "harness_index", _always({})),
    "attention-bind-first-found": (ATTENTION, "bind_session", _bind_first_found),
    "attention-chat-never-cut": (ATTENTION, "chat_entry", _chat_never_cut),
    "attention-chat-leaks-input": (ATTENTION, "question_text", _question_is_whole_input),
    "attention-digest-moves": (ATTENTION, "attention_digest", _digest_moves),
    "attention-outside-root-opened": (ATTENTION, "find_transcript", _outside_root_opened),
    "locate-jump-through-shell": (LOCATE, "_run", _jump_through_shell),
    "attention-binding-rescan": (ATTENTION, "bind_session", _binding_rescan_per_task),
    "attention-transcript-glob-per-task": (ATTENTION, "bind_session", _transcript_glob_per_task),
    "attention-permission-every-task": (ATTENTION, "permission_needed", _permission_every_tail),
    "bench-over-ignored": ("plan_dashboard.bench", "verdict", _always("ok")),
}


def pytest_addoption(parser):
    parser.addoption("--plan-dashboard-mutation", default="", help=f"same as {ENV}; the variable wins")


def _idle_counted(original):
    def mutated(*args, **kwargs):
        tui = importlib.import_module(TUI)
        real = tui.NEEDS_YOU
        tui.NEEDS_YOU = (*real, "idle")
        try:
            return original(*args, **kwargs)
        finally:
            tui.NEEDS_YOU = real
    return mutated


def _session_rows_gone(original):
    def mutated(*args, **kwargs):
        return [row for row in original(*args, **kwargs) if row["kind"] != "session"]
    return mutated


def _row_unstyled(original):
    def mutated(row, *args, **kwargs):
        return original({**row, "style": ""}, *args, **kwargs)
    return mutated


def _chat_read_whatever_the_tab(original):
    def mutated(app):
        tui_app = importlib.import_module(TUI_APP)
        if app.view.chat is not None:
            app.run_worker(tui_app.read_chat_for(app, app.view.chat), group="chat", exclusive=True)
    return mutated


def _read_errors_propagate(original):
    def mutated(app, snapshot):
        return importlib.import_module(TUI).read_attention(snapshot, app.locator, app.transcripts_root), None
    return mutated


def _quit_waits_for_the_load(original):
    async def mutated(work):
        return await importlib.import_module("asyncio").get_running_loop().run_in_executor(None, work)
    return mutated


def _delivery_unguarded(original):
    def mutated(loop, future, outcome):
        ok, value = outcome
        loop.call_soon_threadsafe(future.set_result if ok else future.set_exception, value)
    return mutated


def _chat_reads_not_exclusive(original):
    def mutated(app):
        tui_app = importlib.import_module(TUI_APP)
        if app.view.tab == "chat" and app.view.chat is not None:
            app.last_chat_read = app.clock()
            app.run_worker(tui_app.read_chat_for(app, app.view.chat), group="chat")
    return mutated


def _root_estimate_dropped(original):
    def mutated(detail, now):
        estimate = {**detail["totals"]["estimate"], "root_cost_usd": False}
        return original({**detail, "totals": {**detail["totals"], "estimate": estimate}} if detail["readable"] else detail,
                        now)
    return mutated


def _state_written_on_refresh(original):
    def mutated(app, *args, **kwargs):
        result = original(app, *args, **kwargs)
        _touch_state_file(Path(app.state_root))
        return result
    return mutated


TUI_MUTATIONS.update({
    "tui-waiting-unmarked": (TUI, "wait_mark", _always("")),
    "tui-waiting-uncounted": (TUI, "waiting_count", _always(0)),
    "tui-waiting-idle-counted": (TUI, "waiting_count", _idle_counted),
    "tui-session-rows-dropped": (TUI, "overview_rows", _session_rows_gone),
    "tui-chat-ask-dropped": (ATTENTION, "question_text", _always("")),
    "tui-app-chat-absent": (TUI_APP, "read_chat_of", _always((None, None))),
    "tui-app-chat-stale": (TUI_APP, "clear_chat", _nothing),
    "tui-app-chat-late-apply": (TUI_APP, "chat_is_current", _always(True)),
    "tui-app-chat-read-always": (TUI_APP, "start_chat_read", _chat_read_whatever_the_tab),
    "tui-app-attention-error-blanks": (TUI_APP, "read_overlay", _read_errors_propagate),
    "tui-app-rows-unstyled": (TUI_APP, "row_cells", _row_unstyled),
    "tui-app-chat-keys-swallowed": (TUI_APP, "scroll_chat", _nothing),
    "tui-app-writes-state": (TUI_APP, "refresh_if_due", _state_written_on_refresh),
})

def _jump_key_ignored(original):
    def mutated(view, key):
        return view if key == "g" else original(view, key)
    return mutated


def _return_hint_dropped(original):
    def mutated(target, result):
        return original({**target, "return_hint": ""}, result)
    return mutated


def _jump_runner(**options):
    def wrap(original):
        def mutated(argv):
            locate = importlib.import_module(LOCATE)
            return locate.subprocess.run(argv, **{"capture_output": True, "text": True, **options})
        return mutated
    return wrap


def _jump_session_as_task(original):
    def mutated(subject, attention_payload):
        return original(("task", subject[1]), attention_payload)
    return mutated


def _task_column_third(original):
    return ("wait", "session", "task", *original[3:])


def _css_dropped(original):
    # a class attribute, not a function: the mutation edits the class in place
    original.CSS = ""
    return original


def _mode_dropped(original):
    def mutated(include_all, count):
        return f"{count} tasks"
    return mutated


TUI_MUTATIONS.update({
    "tui-columns-task-not-first": (TUI, "OVERVIEW_COLUMNS", _task_column_third),
    "tui-app-screen-scrolls": (TUI_APP, "DashboardApp", _css_dropped),
    "tui-app-chat-waits-reload": (TUI_APP, "start_chat_read", _nothing),
    "tui-app-all-no-feedback": (TUI_APP, "announce_loading", _nothing),
    "tui-app-mode-unshown": (TUI_APP, "mode_title", _mode_dropped),
    "tui-jump-ignored": (TUI, "handle_key", _jump_key_ignored),
    "tui-jump-no-return-hint": (TUI, "jump_status", _return_hint_dropped),
    "tui-jump-shell": (LOCATE, "_run", _jump_runner(shell=True, timeout=5)),
    "tui-jump-no-timeout": (LOCATE, "_run", _jump_runner(shell=False)),
    "tui-jump-session-ignored": (TUI, "jump_harness", _jump_session_as_task),
    "tui-jump-bound-ignored": (TUI, "bound_jump_target", _always(None)),
    "tui-app-jump-unbound": (TUI_APP, "jump_from", _nothing),
    "tui-jump-writes-state": (TUI_APP, "jump_from", _state_written_on_refresh),
    "tui-root-transcript-unmarked": (TUI, "detail_tree", _root_estimate_dropped),
    "tui-app-quit-waits-load": (TUI_APP, "in_daemon_thread", _quit_waits_for_the_load),
    "tui-app-callback-after-exit": (TUI_APP, "deliver", _delivery_unguarded),
    "tui-app-chat-out-of-order": (TUI_APP, "start_chat_read", _chat_reads_not_exclusive),
    "tui-app-loading-title-overwritten": (TUI_APP, "title_is_current", _always(True)),
})


def _table_waits_for_the_overlay(original):
    async def _load(self):
        tui_app, model = importlib.import_module(TUI_APP), importlib.import_module("plan_dashboard.model")
        now, include_all = self.last_collect, self.view.include_all
        snapshot = await tui_app.in_daemon_thread(lambda: model.collect(
            self.state_root, now=now, window_hours=self.window_hours, include_all=include_all,
            sessions=self.sessions, cost_log=self.cost_log))
        overlay, _ = await tui_app.in_daemon_thread(lambda: tui_app.read_overlay(self, snapshot))
        self.overlay = overlay if overlay is not None else self.overlay
        self.snapshot, self.read_at = snapshot, now
        tui_app.show_table(self, snapshot, now, include_all)
        self._finish_load()

    original._load = _load
    return original


def _tree_waits_for_the_reload(original):
    def mutated(app):
        async def after_the_reload():
            while app._loading:
                await importlib.import_module("asyncio").sleep(0.05)
            original(app)

        app.run_worker(after_the_reload(), group="detail-after-reload")
    return mutated


def _detail_reads_not_exclusive(original):
    def mutated(app):
        tui_app = importlib.import_module(TUI_APP)
        if app.view.tab == "detail" and app.view.selected:
            if app.view.selected != app.tree_read_for:
                tui_app.show_tree_loading(app)
            app.last_detail_read = app.clock()
            app.run_worker(tui_app.read_detail_for(app, app.view.selected, app.clock()), group="detail")
    return mutated


TUI_MUTATIONS.update({
    "tui-app-table-waits-overlay": (TUI_APP, "DashboardApp", _table_waits_for_the_overlay),
    "tui-app-tree-waits-reload": (TUI_APP, "start_detail_read", _tree_waits_for_the_reload),
    "tui-app-tree-no-placeholder": (TUI_APP, "show_tree_loading", _nothing),
    "tui-app-detail-out-of-order": (TUI_APP, "start_detail_read", _detail_reads_not_exclusive),
    "tui-app-tick-cancels-read": (TUI_APP, "read_in_flight", _always(False)),
})

def _order_without_transcripts(original):
    def mutated(tasks, activity):
        return original(tasks, {})
    return mutated


def _child_cache_dropped(original):
    def mutated(state_root, **kwargs):
        model = importlib.import_module(MODEL)
        with model.CACHE_LOCK:
            model._CHILDREN.clear()
        return original(state_root, **kwargs)
    return mutated


def _child_index_unbounded(original):
    def mutated(state_root, **kwargs):
        kwargs.pop("since", None)
        return original(state_root, **kwargs)
    return mutated


def _every_row_in_view(original):
    def mutated(app):
        return list(app.view.session_ids)
    return mutated


def _marks_uncached(original):
    def mutated(app, ids, order):
        importlib.import_module(ATTENTION).clear_cache()
        return original(app, ids, order)
    return mutated


def _counter_from_the_read_marks(original):
    def mutated(app):
        return {"tasks": app.marks, "sessions": []}
    return mutated


def _unread_rows_blank(original):
    def mutated(app):
        shown = original(app)
        if shown is None or app.snapshot is None:
            return shown
        blank = {t["session_id"]: {"waiting": None} for t in app.snapshot["tasks"]}
        return {**shown, "tasks": {**blank, **shown["tasks"]}}
    return mutated


MUTATIONS.update({
    "model-child-index-rereads": (MODEL, "child_index", _child_cache_dropped),
    "model-child-index-no-bound": (MODEL, "child_index", _child_index_unbounded),
})

TUI_MUTATIONS.update({
    "order-ignores-transcript": (TUI, "activity_order", _order_without_transcripts),
    "tui-app-all-overlay-eager": (TUI_APP, "visible_ids", _every_row_in_view),
    "tui-app-all-overlay-no-cache": (TUI_APP, "read_marks_of", _marks_uncached),
    "tui-app-all-counter-partial": (TUI_APP, "counted_marks", _counter_from_the_read_marks),
    "tui-app-all-overlay-no-rescan": (TUI_APP, "marks_due", _always([])),
    "tui-app-mark-unread-blank": (TUI_APP, "shown_marks", _unread_rows_blank),
})

ATTENTION_MUTATIONS["attention-cache-ignores-locator"] = ("plan_dashboard.locate", "inputs_stamp", _always((1,)))

WEB_PAGE_MUTATIONS.update({
    "web-waiting-unmarked": (WEB, "page_bytes", _page_edit(
        'const wait = WAIT_MARKS[waiting] ? " wait-" + cssName(waiting) : "";', 'const wait = "";')),
    "web-chat-poll-absent": (WEB, "page_bytes", _page_edit(
        "chatTimer = setInterval(loadChat, CHAT_POLL_MS);", "chatTimer = null;")),
    "web-chat-stale": (WEB, "page_bytes", _page_edits(
        ("    if (wanted !== selected) return;\n    if (!response.ok) return;\n", "    if (!response.ok) return;\n"),
        ("const chat = await response.json();\n    if (wanted !== selected) return;\n",
         "const chat = await response.json();\n"))),
    "web-chat-shown-not-reset": (WEB, "page_bytes", _page_edit("  chatShown = null;\n  renderTasks();", "  renderTasks();")),
    "web-chat-not-cleared-on-switch": (WEB, "page_bytes", _page_edit(
        'document.getElementById("detail-chat").replaceChildren(el("h2", "Chat"), el("p", "loading…", "dim"));', "")),
    "web-attention-error-applied": (WEB, "page_bytes", _page_edit(
        "if (response.ok) applyAttention(await response.json());", "applyAttention(await response.json());")),
    "web-chat-poll-never-stops": (WEB, "page_bytes", _page_edit(
        "clearInterval(chatTimer);\n  chatTimer = null;", "chatTimer = null;")),
    "web-attention-no-initial-fetch": (WEB, "page_bytes", _page_edit("source.onopen = loadAttention;", "")),
    "web-waiting-idle-counted": (WEB, "page_bytes", _page_edit(
        'const NEEDS_YOU = ["choice", "permission"];', 'const NEEDS_YOU = ["choice", "permission", "idle"];')),
    "web-session-rows-dropped": (WEB, "page_bytes", _page_edit("attention.sessions.forEach(", "[].forEach(")),
    "web-chat-ask-dropped": (WEB, "page_bytes", _page_edit(
        'el("span", entry.text, "chat-text")', 'el("span", entry.tool ? "" : entry.text, "chat-text")')),
})


def pytest_configure(config):
    global applied
    name = os.environ.get(ENV) or config.getoption("--plan-dashboard-mutation")
    if not name:
        return
    known = {**MUTATIONS, **TUI_MUTATIONS, **WEB_MUTATIONS, **WEB_PAGE_MUTATIONS, **PUBLISH_MUTATIONS,
             **ATTENTION_MUTATIONS}
    if name not in known:
        raise pytest.UsageError(f"{ENV}={name!r} is not a known mutation; known: {sorted(known)}")
    module_name, attr, wrapper = known[name]
    module = importlib.import_module(module_name)
    setattr(module, attr, wrapper(getattr(module, attr)))
    applied = name


def pytest_terminal_summary(terminalreporter):
    terminalreporter.write_line(f"plan-dashboard mutation: {applied + ' applied' if applied else 'none'}")


# Exact calls that fail with the named mutations, including parameter ids.
def rewritten_files():
    """Only the model family participates in the gate catalogue."""
    return sorted({"scripts/" + module.replace(".", "/") + ".py" for module, _, _ in MUTATIONS.values()})


def named_tests():
    return [f"scripts/tests/test_plan_dashboard_model.py::{KILLERS[name]}" for name in MUTATIONS]


KILLERS = {
    "model-all-hides-unlinked-spawns": "test_all_lists_an_unlinked_spawn_because_no_root_shows_its_work",
    "model-attribution-by-time": "test_spawn_rows_are_attributed_by_stage_then_plan_then_time_and_foreign_rows_are_excluded",
    "model-cache-unlocked": "test_cache_advance_runs_under_the_cache_lock_and_threads_agree",
    "model-child-index-no-bound": "test_the_child_index_since_skips_older_uncached_files_and_widens_lazily",
    "model-child-index-rereads": "test_the_child_index_rereads_only_a_changed_state_file",
    "model-child-reads-parent-transcript": "test_a_linked_child_is_priced_from_its_own_transcript_only",
    "model-detail-writes": "test_collect_detail_and_cli_write_nothing_under_the_agent_home",
    "model-drops-unreadable": "test_a_windowed_listing_holds_each_window_and_what_is_active_now",
    "model-estimate-unflagged": "test_estimate_flags_mark_inferred_values_only",
    "model-ignores-selection": "test_default_selection_shows_only_active_and_idle",
    "model-ignores-window": "test_each_liveness_value_follows_its_rule",
    "model-ledger-foreign-plan": "test_spawn_rows_are_attributed_by_stage_then_plan_then_time_and_foreign_rows_are_excluded",
    "model-ledger-foreign-session": "test_spawn_rows_are_attributed_by_stage_then_plan_then_time_and_foreign_rows_are_excluded",
    "model-lists-children": "test_out_of_window_parent_of_an_in_window_child_is_read_and_others_are_not",
    "model-lists-unlinked-spawns": "test_an_unlinked_spawn_and_its_child_stay_out_of_the_default_listing",
    "model-locks": "test_collect_detail_and_cli_write_nothing_under_the_agent_home",
    "model-nested-spawn-zero": "test_nested_windows_report_spawn_as_not_attributed_not_as_zero",
    "model-open-window-now": "test_phase_windows_come_from_the_history",
    "model-retry-single-read": "test_a_file_unreadable_once_is_read_again",
    "model-retry-without-pause": "test_the_second_read_of_a_torn_file_waits_for_the_writer",
    "model-root-after-resolve-kept": "test_json_detail_carries_the_totals_once_per_task_and_counts_the_root",
    "model-root-before-first-kept": "test_json_detail_carries_the_totals_once_per_task_and_counts_the_root",
    "model-root-missing-zero": "test_no_transcript_gives_a_null_root_cost_never_zero",
    "model-sidecar-kept": "test_sidecar_files_are_not_tasks",
    "model-transcript-reread": "test_second_detail_opens_no_transcript_and_an_append_is_read_incrementally",
    "model-windows-keep-idle": "test_a_windowed_listing_holds_each_window_and_what_is_active_now",
    "model-windows-unknown-hide-idle": "test_default_selection_shows_only_active_and_idle",
    "model-writes-state": "test_collect_detail_and_cli_write_nothing_under_the_agent_home",
    "order-ignores-transcript": "test_a_fresh_transcript_moves_a_task_with_an_old_last_activity_above_a_newer_one",
    "tui-chat-ask-dropped": "test_chat_lines_show_a_tool_name_and_an_asked_question_with_its_options",
    "tui-columns-task-not-first": "test_overview_row_cells",
    "tui-confinement-blind": "test_textual_importers_sees_every_import_form_and_nothing_else",
    "tui-estimate-unmarked": "test_overview_row_cells",
    "tui-ignores-now": "test_overview_row_cells",
    "tui-jump-bound-ignored": "test_a_task_jumps_through_any_bound_session_that_has_a_window[subject0-tried0]",
    "tui-jump-ignored": "test_g_requests_a_jump_once_on_every_tab",
    "tui-jump-no-return-hint": "test_jump_runs_the_plugin_argv_without_a_shell_under_a_bound_and_names_the_way_back",
    "tui-jump-no-timeout": "test_jump_runs_the_plugin_argv_without_a_shell_under_a_bound_and_names_the_way_back",
    "tui-jump-session-ignored": "test_a_session_row_jumps_with_its_own_harness_id_and_a_task_with_its_bound_one",
    "tui-jump-shell": "test_jump_runs_the_plugin_argv_without_a_shell_under_a_bound_and_names_the_way_back",
    "tui-keys-ignored": "test_cursor_keys_move_and_clamp[keys0-1]",
    "tui-overview-blank": "test_overview_row_cells",
    "tui-root-transcript-unmarked": "test_the_totals_line_marks_a_root_priced_from_a_transcript_and_says_not_counted_without_one",
    "tui-session-rows-dropped": "test_session_rows_are_sorted_by_their_transcripts_mtime",
    "tui-waiting-idle-counted": "test_the_header_counts_rows_that_need_the_user_and_not_idle_ones",
    "tui-waiting-uncounted": "test_the_header_counts_rows_that_need_the_user_and_not_idle_ones",
    "tui-waiting-unmarked": "test_overview_row_cells",
    "tui-writes-state": "test_the_console_view_writes_nothing",
    "tui-app-all-counter-partial": "test_the_all_mode_counter_counts_the_live_set_like_live_mode",
    "tui-app-all-no-feedback": "test_a_toggle_names_the_load_at_once_and_then_the_mode_and_count",
    "tui-app-all-overlay-eager": "test_all_mode_reads_the_marks_of_the_rows_in_view_only_and_each_once_per_change",
    "tui-app-all-overlay-no-cache": "test_all_mode_reads_the_marks_of_the_rows_in_view_only_and_each_once_per_change",
    "tui-app-all-overlay-no-rescan": "test_all_mode_reads_the_marks_of_the_rows_in_view_only_and_each_once_per_change",
    "tui-app-attention-error-blanks": "test_a_failing_attention_or_chat_read_keeps_the_task_table_and_names_the_error[read_attention]",
    "tui-app-callback-after-exit": "test_a_read_that_ends_after_the_app_exited_raises_nothing",
    "tui-app-chat-absent": "test_the_mark_and_the_chat_follow_a_transcript_that_grows_after_a_tick",
    "tui-app-chat-keys-swallowed": "test_j_k_up_and_down_scroll_the_chat_and_leave_the_task_cursor",
    "tui-app-chat-late-apply": "test_a_chat_answer_for_another_task_is_not_shown_on_the_open_chat_tab",
    "tui-app-chat-out-of-order": "test_a_chat_read_that_ends_after_a_newer_one_is_dropped",
    "tui-app-chat-read-always": "test_the_chat_is_read_only_while_the_chat_tab_is_open",
    "tui-app-chat-stale": "test_opening_another_task_shows_no_chat_of_the_previous_one_while_its_own_loads",
    "tui-app-chat-waits-reload": "test_the_chat_shows_within_two_seconds_though_the_reload_is_still_running",
    "tui-app-detail-keys-swallowed": "test_j_k_right_and_left_drive_the_tree",
    "tui-app-detail-out-of-order": "test_a_detail_read_that_ends_after_a_newer_one_is_dropped",
    "tui-app-detail-unfocused": "test_the_detail_tree_opens_collapsed_with_focus_on_the_tree_by_enter",
    "tui-app-expand-global": "test_the_tree_state_of_one_task_is_not_carried_to_another",
    "tui-app-jump-unbound": "test_g_on_the_tasks_tab_jumps_to_the_task_under_the_cursor_and_names_the_way_back",
    "tui-app-loading-title-overwritten": "test_the_loading_title_survives_a_reload_issued_before_the_toggle",
    "tui-app-mark-unread-blank": "test_all_mode_reads_the_marks_of_the_rows_in_view_only_and_each_once_per_change",
    "tui-app-mode-unshown": "test_a_toggle_names_the_load_at_once_and_then_the_mode_and_count",
    "tui-app-no-refresh": "test_the_view_reads_again_once_the_interval_has_passed",
    "tui-app-quit-waits-load": "test_q_returns_to_the_shell_within_two_seconds_while_a_reload_is_still_running",
    "tui-app-rows-unstyled": "test_rows_carry_the_waiting_mark_style_and_the_header_count",
    "tui-app-screen-scrolls": "test_no_tab_scrolls_the_screen_and_the_tabs_row_sits_below_the_header[detail-size0]",
    "tui-app-table-waits-overlay": "test_the_table_and_its_title_show_before_the_waiting_marks_are_read",
    "tui-app-tick-cancels-read": "test_ticks_leave_the_reads_in_flight_alone_and_each_lands_once_released",
    "tui-app-tree-expanded": "test_the_detail_tree_opens_collapsed_with_focus_on_the_tree_by_enter",
    "tui-app-tree-no-placeholder": "test_another_task_shows_loading_in_the_tree_at_once_and_none_of_the_previous_one",
    "tui-app-tree-state-forgotten": "test_a_refresh_keeps_what_the_user_opened_and_the_cursor_though_the_label_changes",
    "tui-app-tree-waits-reload": "test_the_detail_tree_fills_while_the_reload_is_still_running",
    "tui-app-writes-state": "test_the_tree_pilot_runs_inside_the_read_only_guard",
    "tui-jump-writes-state": "test_g_on_the_tasks_tab_jumps_to_the_task_under_the_cursor_and_names_the_way_back",
    "web-bind-open": "test_check_bind_refuses_a_non_loopback_address[0.0.0.0]",
    "web-events-every-tick": "test_the_first_event_arrives_on_connect_and_an_unchanged_state_sends_no_second_one",
    "web-head-streams": "test_head_returns_the_headers_without_a_body_and_never_streams",
    "web-host-open": "test_a_foreign_or_missing_host_is_refused_on_every_route[evil.example]",
    "web-method-open": "test_a_refused_write_closes_the_connection_so_its_body_is_not_parsed_as_a_request",
    "web-writes-state": "test_page_is_served_and_the_server_is_bound_to_loopback_only",
    "web-attention-error-applied": "test_a_failed_attention_fetch_leaves_the_overlay_already_shown",
    "web-attention-no-initial-fetch": "test_a_fresh_page_asks_for_the_attention_overlay_when_its_event_source_opens_and_marks_the_waiting_rows",
    "web-chat-ask-dropped": "test_a_session_row_shows_its_name_or_id_and_dashes_and_its_click_opens_only_the_chat",
    "web-chat-not-cleared-on-switch": "test_opening_another_row_clears_the_chat_and_shows_that_rows_even_when_both_chats_are_equal",
    "web-chat-poll-absent": "test_opening_the_panel_fetches_the_chat_and_a_poll_one_interval_later_shows_a_new_entry",
    "web-chat-poll-never-stops": "test_closing_the_panel_stops_the_chat_poll",
    "web-chat-shown-not-reset": "test_opening_another_row_clears_the_chat_and_shows_that_rows_even_when_both_chats_are_equal",
    "web-chat-stale": "test_a_chat_answer_that_arrives_after_another_row_was_opened_is_dropped[fetch]",
    "web-colours-absent": "test_liveness_stays_in_the_row_text_and_each_row_takes_its_liveness_background",
    "web-contrast-low": "test_every_text_colour_meets_wcag_aa_on_every_background_of_its_theme[dark]",
    "web-detail-no-close": "test_esc_and_the_close_control_each_close_the_panel_and_return_focus_to_its_row[esc]",
    "web-detail-offscreen": "test_the_rule_for_the_panel_pins_it_to_the_viewport_and_bounds_its_height",
    "web-detail-unscrollable": "test_the_rule_for_the_panel_pins_it_to_the_viewport_and_bounds_its_height",
    "web-row-click-dead": "test_a_row_click_opens_the_hidden_panel_filled_with_that_task_focused_and_the_row_selected",
    "web-session-rows-dropped": "test_a_fresh_page_asks_for_the_attention_overlay_when_its_event_source_opens_and_marks_the_waiting_rows",
    "web-task-name-dropped": "test_a_task_row_starts_with_the_task_name_and_shows_only_the_first_eight_characters_of_the_session_id",
    "web-waiting-idle-counted": "test_a_fresh_page_asks_for_the_attention_overlay_when_its_event_source_opens_and_marks_the_waiting_rows",
    "web-waiting-unmarked": "test_a_fresh_page_asks_for_the_attention_overlay_when_its_event_source_opens_and_marks_the_waiting_rows",
}
