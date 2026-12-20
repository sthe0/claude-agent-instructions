"""A scripted OpenAI-compatible chat-completions server: the only model the probe suite uses.

The scenario file is JSON: ``{"models": {"<model id>": [turn, ...]}}``. Each request
that carries tools consumes the next turn of its model (an exhausted script answers
``"done"``). A turn is ``{"text": "..."}`` or ``{"tool_calls": [{"name": n, "arguments": {...}}]}``
(both may be present); ``"error": <http status>`` answers that status instead and ``"hang": <seconds>``
delays the answer. Requests without tools (title generation) get a fixed reply and
consume nothing. Every request is appended to ``requests.jsonl`` beside the scenario file.
A top-level ``"hold"`` key holds one answer until a file signal (``StubState.hold_after_tool_result``).
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLAIN_REPLY = "stub title"
EXHAUSTED_REPLY = "done"
ABSENT_FILE = "absent-file"

_EDITOR_CALL_ARG_KEY: dict[str, str] | None = None


def _editor_call_arg_keys() -> dict[str, str]:
    """Tool ids whose call is editor-shaped, mapped to the argument key holding their target path:
    the gated editor (``oe.EDITOR_TOOLS``, key ``path``) and the probe plugin's own editor-shaped
    tool (``probe_editor``, key ``file_path``, scripts/opencode_probe/plugin/index.mjs)."""
    global _EDITOR_CALL_ARG_KEY
    if _EDITOR_CALL_ARG_KEY is None:
        from lib import opencode_events as oe
        _EDITOR_CALL_ARG_KEY = {**{t: "path" for t in oe.EDITOR_TOOLS}, "probe_editor": "file_path"}
    return _EDITOR_CALL_ARG_KEY


def _file_sha256(path: str) -> str:
    p = Path(path)
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ABSENT_FILE


class StubState:
    def __init__(self, scenario_path: Path):
        self.scenario_path = Path(scenario_path)
        self.requests_path = self.scenario_path.parent / "requests.jsonl"
        self.lock = threading.Lock()
        self.pending_editor_calls: dict[str, str] = {}
        self.reload()

    def reload(self) -> None:
        """Read the scenario file again (the harness writes it once the port is known)."""
        with self.lock:
            self.scenario = json.loads(self.scenario_path.read_text(encoding="utf-8"))
            self.cursor: dict[str, int] = {}
            self.held = False

    def hold_after_tool_result(self, has_tools: bool, messages: list[dict]) -> None:
        """The scenario's ``"hold": {"call_id", "signal_dir", "bound_s"}`` holds the answer to the first
        request that offers tools and carries that call's result: it writes ``b.trigger`` in the signal
        dir and waits for ``b.done`` (the probe plugin's session read returned) or for the bound."""
        hold = self.scenario.get("hold")
        if not hold or not has_tools or not any(
                m.get("role") == "tool" and m.get("tool_call_id") == hold["call_id"] for m in messages):
            return
        with self.lock:
            if self.held:
                return
            self.held = True
        signal_dir = Path(hold["signal_dir"])
        signal_dir.mkdir(parents=True, exist_ok=True)
        started = time.time() * 1000
        (signal_dir / "b.trigger").write_text(str(started), encoding="utf-8")
        deadline = time.monotonic() + float(hold.get("bound_s", 60))
        done = signal_dir / "b.done"
        while not done.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.log({"hold": {"call_id": hold["call_id"], "started": started, "ended": time.time() * 1000,
                           "ended_by": "read" if done.exists() else "bound"}})

    def next_turn(self, model: str, has_tools: bool) -> tuple[dict, int]:
        if not has_tools:
            return {"text": PLAIN_REPLY}, -1
        with self.lock:
            index = self.cursor.get(model, 0)
            self.cursor[model] = index + 1
        script = self.scenario.get("models", {}).get(model, [])
        return (script[index] if index < len(script) else {"text": EXHAUSTED_REPLY}), index

    def log(self, entry: dict) -> None:
        with self.lock, self.requests_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")

    def resolve_editor_calls(self, messages: list[dict]) -> None:
        """A request whose messages echo an editor call's result is the moment to hash the
        target's bytes AFTER that call: the file is logged at most once more after this (method 6)."""
        resolved = []
        with self.lock:
            for message in messages:
                call_id = message.get("tool_call_id")
                if call_id and call_id in self.pending_editor_calls:
                    resolved.append((call_id, self.pending_editor_calls.pop(call_id)))
        for call_id, target in resolved:
            self.log({"editor_call_after": {"id": call_id, "sha256_after": _file_sha256(target)}})

    def script_editor_calls(self, model: str, turn: dict, index: int) -> None:
        """Log, for each editor-shaped call this turn scripts, its id, arguments, target and the
        target's bytes right now (after any earlier call on it has already run)."""
        arg_keys = _editor_call_arg_keys()
        for i, call in enumerate(turn.get("tool_calls") or []):
            key = arg_keys.get(call.get("name"))
            target = (call.get("arguments") or {}).get(key) if key else None
            if not target:
                continue
            call_id = f"call_{model}_{index}_{i}"
            with self.lock:
                self.pending_editor_calls[call_id] = target
            self.log({"editor_call_before": {"id": call_id, "tool": call.get("name"),
                                             "arguments": call.get("arguments") or {}, "target": target,
                                             "sha256_before": _file_sha256(target)}})


def _chunk(model: str, delta: dict, finish: str | None, usage: dict | None = None) -> dict:
    out = {"id": "stub-1", "object": "chat.completion.chunk", "created": 0, "model": model,
           "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if usage:
        out["usage"] = usage
    return out


def _stream_events(model: str, turn: dict, turn_index: int) -> list[dict]:
    events = [_chunk(model, {"role": "assistant", "content": ""}, None)]
    if turn.get("text"):
        events.append(_chunk(model, {"content": turn["text"]}, None))
    calls = turn.get("tool_calls") or []
    for i, call in enumerate(calls):
        events.append(_chunk(model, {"tool_calls": [{
            "index": i, "id": f"call_{model}_{turn_index}_{i}", "type": "function",
            "function": {"name": call["name"], "arguments": json.dumps(call.get("arguments", {}))}}]}, None))
    usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    events.append(_chunk(model, {}, "tool_calls" if calls else "stop", usage))
    return events


def _make_handler(state: StubState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def _send_json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            state.log({"get": self.path})
            self._send_json({"object": "list", "data": [
                {"id": m, "object": "model"} for m in state.scenario.get("models", {})]})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            model = body.get("model", "")
            tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
            state.resolve_editor_calls(body.get("messages") or [])
            turn, index = state.next_turn(model, bool(tools))
            state.log({"path": self.path, "model": model, "tools": tools, "turn": index,
                       "tool_specs": {t["function"]["name"]: t["function"].get("parameters")
                                      for t in body.get("tools") or []},
                       "tool_descriptions": {t["function"]["name"]: t["function"].get("description")
                                             for t in body.get("tools") or []},
                       "messages": body.get("messages"), "stream": bool(body.get("stream"))})
            if bool(tools):
                state.script_editor_calls(model, turn, index)
            state.hold_after_tool_result(bool(tools), body.get("messages") or [])
            if turn.get("hang"):
                time.sleep(float(turn["hang"]))
            if turn.get("error"):
                self._send_json({"error": {"message": "stub model error", "type": "stub_error"}},
                                int(turn["error"]))
                return
            events = _stream_events(model, turn, index)
            if not body.get("stream"):
                final = events[-1]
                message = {"role": "assistant", "content": turn.get("text") or None}
                calls = [e["choices"][0]["delta"]["tool_calls"][0] for e in events
                         if e["choices"][0]["delta"].get("tool_calls")]
                if calls:
                    message["tool_calls"] = [{k: v for k, v in c.items() if k != "index"} for c in calls]
                self._send_json({"id": "stub-1", "object": "chat.completion", "created": 0,
                                 "model": model, "usage": final["usage"],
                                 "choices": [{"index": 0, "message": message,
                                              "finish_reason": final["choices"][0]["finish_reason"]}]})
                return
            payload = b"".join(f"data: {json.dumps(e)}\n\n".encode() for e in events) + b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def start_stub(scenario_path: Path) -> tuple[ThreadingHTTPServer, int]:
    """Serve ``scenario_path`` on an ephemeral loopback port in a daemon thread."""
    state = StubState(scenario_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(state))
    server.daemon_threads = True
    server.stub_state = state
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def serve_forever(scenario_path: Path, port_file: Path) -> int:
    server, port = start_stub(scenario_path)
    Path(port_file).write_text(str(port), encoding="utf-8")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()
    return 0
