"""Loopback Messages API fixture for the instruction smoke's real CLI and hooks."""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


READ_ID = "toolu_smoke_read"
EDIT_ID = "toolu_smoke_edit"


def reply_block(request: dict, target: Path | None) -> dict:
    tools = {tool.get("name") for tool in request.get("tools", [])}
    if target is not None and {"Read", "Edit"} <= tools:
        results = {
            block.get("tool_use_id") for message in request["messages"]
            if message["role"] == "user" and isinstance(message["content"], list)
            for block in message["content"] if block.get("type") == "tool_result"
        }
        args = {"file_path": str(target)}
        if READ_ID not in results:
            return dict(type="tool_use", id=READ_ID, name="Read", input=args)
        if EDIT_ID not in results:
            return dict(type="tool_use", id=EDIT_ID, name="Edit",
                        input={**args, "old_string": "original", "new_string": "changed"})
    return {"type": "text", "text": "Done."}


def stream_message(message: dict) -> bytes:
    block, = message["content"]
    if block["type"] == "tool_use":
        start = {**block, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
    else:
        start = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": block["text"]}
    events = [
        ("message_start", {"message": {**message, "content": [], "stop_reason": None}}),
        ("content_block_start", {"index": 0, "content_block": start}),
        ("content_block_delta", {"index": 0, "delta": delta}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                           "usage": {"output_tokens": 1}}),
        ("message_stop", {}),
    ]
    return "".join(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n"
                   for kind, data in events).encode()


@contextmanager
def endpoint(target: Path | None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass  # The request contains the composed instructions.

        def do_POST(self):
            path = self.path.partition("?")[0]
            if path not in ("/v1/messages", "/v1/messages/count_tokens"):
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            content_type = "application/json"
            if path.endswith("/count_tokens"):
                body = b'{"input_tokens":1}'
            else:
                block = reply_block(request, target)
                message = dict(type="message", role="assistant", id="msg_smoke",
                               model=request["model"], content=[block], stop_sequence=None,
                               stop_reason="tool_use" if block["type"] == "tool_use" else "end_turn",
                               usage={"input_tokens": 1, "output_tokens": 1})
                if request.get("stream"):
                    content_type = "text/event-stream"
                    body = stream_message(message)
                else:
                    body = json.dumps(message).encode()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
