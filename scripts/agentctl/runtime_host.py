"""Sticky per-session binding: which coordination host (Claude Code or Cursor)
this session dispatches specialists and advisory judges through.

A session binds (best-effort at start/reset, required at classify) and a root
session never rebinds mid-flight: the coordinating process itself does not change
host partway through a task. Only a NEW root session taking the task over, on the
other host, rebinds it (see bind_runtime_host), and the takeover is kept in
state.host_binds. Every downstream spawn (dispatch.py's
spawn_cli_for) and every judge/extractor call (advisor.py, marker_extract.py)
reads this ONE field rather than re-detecting per call — so a transient
environment change (e.g. CURSOR_API_KEY unset mid-session) can never silently
flip which CLI a later stage shells out to.
"""
from __future__ import annotations

import datetime as dt
import os

from lib import hook_wiring, host_llm, host_stamp
from lib.runtime_models import HOST_CLAUDE, HOST_CURSOR, HOST_OPENCODE, HOSTS

__all__ = [
    "HOST_CLAUDE",
    "HOST_CURSOR",
    "HOSTS",
    "detect_host",
    "resolve_host",
    "bind_runtime_host",
    "require_bound_host",
    "HostAmbiguousError",
    "HostConflictError",
]


class HostAmbiguousError(Exception):
    """Neither an explicit --host nor an ambient signal determines the host."""


class HostConflictError(Exception):
    """An explicit --host contradicts the session's already-bound runtime_host."""


BINDABLE_HOSTS = (*HOSTS, HOST_OPENCODE)


def detect_host() -> "str | None":
    """Best-effort ambient host detection; None when no signal is conclusive.

    AGENTCTL_RUNTIME_HOST=opencode wins first: the OpenCode gate shim runs under
    that marker and a Claude session id may be inherited from a parent shell.
    Otherwise CLAUDE_CODE_SESSION_ID wins outright — Claude Code stamps this on
    every real session. Absent that, Cursor is inferred only when its CLI is
    actually runnable (lib.host_llm.preflight: agent/cursor-agent on PATH AND
    a usable API key) — either half alone is too weak to name the host (a
    stray key file or a stray binary on PATH proves nothing about which host
    launched THIS process)."""
    if os.environ.get("AGENTCTL_RUNTIME_HOST") == HOST_OPENCODE:
        return HOST_OPENCODE
    if os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return HOST_CLAUDE
    ok, _ = host_llm.preflight(HOST_CURSOR)
    return HOST_CURSOR if ok else None


def _strong_signal() -> "str | None":
    """The ambient host named by the process's own markers, without the Cursor
    preflight: a takeover must not follow a mere runnable CLI on PATH."""
    if os.environ.get("AGENTCTL_RUNTIME_HOST") == HOST_OPENCODE:
        return HOST_OPENCODE
    if os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return HOST_CLAUDE
    return None


def _is_spawned_child() -> bool:
    """A specialist's process carries its recursion depth or its own engine session; neither is a
    root session, so neither may take a task over."""
    depth = os.environ.get("AGENT_RECURSION_DEPTH", "")
    return bool(os.environ.get("AGENTCTL_OWN_SESSION")) or (depth.isdigit() and int(depth) > 0)


def _is_takeover(state, root_session_id: "str | None") -> bool:
    """A takeover is a root session the state has not recorded, on a state that records at least one
    root session by id. A legacy state (only the all-null leading entry) and a state first bound
    without a harness id hold no recorded root, so a call there cannot be told from the running
    root and keeps the sticky refusal."""
    recorded = [bind.get("root_session_id") for bind in state.host_binds if bind.get("root_session_id")]
    return bool(root_session_id) and bool(recorded) and root_session_id not in recorded and not _is_spawned_child()


def hook_wired(basename: str, event: str, tool_name: str) -> bool:
    """Whether the Core hook `basename` runs for `event` on `tool_name` on the detected host: in
    the settings chain the session loads, or on OpenCode as the parity-table row the gate bridge
    runs. Only a definite yes counts; an UNKNOWN settings probe is a no."""
    if detect_host() == HOST_OPENCODE:
        from lib import opencode_events

        return opencode_events.core_hook_row_wired(basename, event, tool_name)
    return getattr(hook_wiring.probe(basename), "status", None) == hook_wiring.WIRED


def resolve_host(explicit: "str | None" = None) -> str:
    """Resolve the host for one bind attempt: an explicit host wins outright
    over auto-detection. Raises HostAmbiguousError when neither determines
    one."""
    if explicit:
        if explicit not in BINDABLE_HOSTS:
            raise ValueError(f"unknown host {explicit!r}; must be one of {BINDABLE_HOSTS}")
        return explicit
    host = detect_host()
    if host is None:
        raise HostAmbiguousError(
            "cannot determine runtime host: no CLAUDE_CODE_SESSION_ID, and no "
            "usable Cursor agent CLI (CURSOR_API_KEY/~/.cursor_api_key + "
            "agent/cursor-agent on PATH). Pass --host claude|cursor explicitly."
        )
    return host


def record_root_bind(state, root_session_id: "str | None") -> None:
    """Append this root session to state.host_binds once, with the host the session is bound
    to. A state bound before host_binds existed already carries its leading all-null entry
    (SessionState.from_dict, keyed on schema_version). Without a root session id nothing is
    recorded."""
    if not root_session_id or state.runtime_host is None:
        return
    if any(bind.get("root_session_id") == root_session_id for bind in state.host_binds):
        return
    version = host_stamp.bind_time_version()
    if state.harness_version is None:
        state.harness_version = version
    state.host_binds.append({
        "root_session_id": root_session_id,
        "host": state.runtime_host,
        "ambient_host": detect_host(),
        "harness_version": version,
        "bound_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    })


def _bound_host_was_ambient(state) -> bool:
    """Whether the host the state is bound to was the host its latest root session's own process named at its
    bind. Only then may an ambient signal alone move the task to another host: a host a root chose against its
    own harness (a Claude root bound with `--host cursor`) changes only by an explicit host of a new root.
    An entry written before `ambient_host` existed has no recorded ambient host and reads as not ambient, so a
    legacy binding that may have been explicit is never flipped by a signal."""
    rooted = [bind for bind in state.host_binds if bind.get("root_session_id")]
    return bool(rooted) and rooted[-1].get("ambient_host") == state.runtime_host


def bind_runtime_host(
    state, explicit: "str | None" = None, *, require: bool = False,
    root_session_id: "str | None" = None,
) -> "str | None":
    """Bind state.runtime_host, sticky once set, and record the root session in host_binds.

    Already bound: a contradicting explicit host raises HostConflictError for a
    root session the state already records (a running session's host never
    changes); a root session id the state has not seen, on a state that records
    at least one root session by id, called from a process that is no spawned
    child, is a takeover — an explicit host, else the strong ambient signal
    (AGENTCTL_RUNTIME_HOST=opencode, or CLAUDE_CODE_SESSION_ID) when the bound
    host was itself the ambient one at its bind (host_binds' `ambient_host`),
    that differs from the bound host rebinds the state, and the new root session
    is appended to host_binds with that host. A host a root chose explicitly
    against its own harness changes only by an explicit host of a new root. A
    legacy state or a root-less first bind holds
    no recorded root id, so nothing there is a takeover. A matching or absent
    host is a no-op returning the bound value.

    Unbound + require=False (cmd_start/cmd_reset's best-effort touchpoint): an
    ambiguous resolution is swallowed (returns None, leaves the session
    unbound) rather than raising — classify is the hard gate, not these.

    Unbound + require=True (cmd_classify): resolution failure raises
    HostAmbiguousError — a session must not reach EXECUTING without knowing
    which host to dispatch through."""
    if state.runtime_host is not None:
        if _is_takeover(state, root_session_id):
            taken = explicit or (_strong_signal() if _bound_host_was_ambient(state) else None)
            if taken and taken != state.runtime_host:
                state.runtime_host = resolve_host(taken)
        elif explicit and explicit != state.runtime_host:
            raise HostConflictError(
                f"session is already bound to runtime_host={state.runtime_host!r}; "
                f"refusing to rebind to {explicit!r} (the host is sticky for the "
                "life of a root session)"
            )
        record_root_bind(state, root_session_id)
        return state.runtime_host
    if require:
        host = resolve_host(explicit)
    else:
        try:
            host = resolve_host(explicit)
        except HostAmbiguousError:
            return None
    state.runtime_host = host
    record_root_bind(state, root_session_id)
    return host


def require_bound_host(state) -> str:
    """The host a session dispatches through. Raises HostAmbiguousError if the
    session never bound one (e.g. a pre-schema-25 state, or one constructed
    directly without running classify)."""
    if state.runtime_host is None:
        raise HostAmbiguousError(
            "session has no bound runtime_host; run classify (or bind_runtime_host) first"
        )
    return state.runtime_host
