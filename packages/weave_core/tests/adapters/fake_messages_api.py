"""A fake Anthropic Messages API, for running the pinned CLI with no network and no spend.

Runs *inside* the agent image (standard library only)::

    python3 fake_messages_api.py '<scenario json>' <command> [args...]

It listens on 127.0.0.1, runs the command with ``ANTHROPIC_BASE_URL`` pointing at itself, and prints
one JSON report: every request received, the usage it answered with, and the command's output.

The fake model makes ``steps`` turns of ``parallel`` ``Bash`` calls, each printing ``step_chars``
characters, then says DONE. ``bursts`` ({"7": 8}) overrides ``parallel`` for single turns, and
``fail_compaction`` answers compaction requests with HTTP 400. Every answer reports
``output_tokens``, whatever it says.

Reported usage is ``characters / chars_per_token`` over the request's system prompt, tools, and
messages, times ``usage_scale``. It is *not* a tokenizer. Setting ``usage_scale`` away from 1 makes
reported usage disagree with the content on purpose, to see which of the two the CLI follows.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEFAULTS: dict[str, Any] = {
    "steps": 0,
    "step_chars": 0,
    "parallel": 1,
    "bursts": {},
    "fail_compaction": False,
    "output_tokens": 20,
    "chars_per_token": 4.0,
    "usage_scale": 1.0,
    "timeout_s": 240,
}
COMPACTION_RE = re.compile(r"detailed summary of (the|this|our) conversation", re.IGNORECASE)
LOGGED_HEADERS = ("anthropic-beta", "anthropic-version", "user-agent")  # never the key


def last_text(body: dict[str, Any]) -> str:
    """Text blocks of the last message (tool results are left out)."""
    messages = body.get("messages") or [{}]
    content = messages[-1].get("content", "")
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content if b.get("type") == "text")


class FakeModel:
    def __init__(self, scenario: dict[str, Any]) -> None:
        self.cfg = {**DEFAULTS, **scenario}
        self.requests: list[dict[str, Any]] = []
        self.steps_done = 0
        self.cached = 0
        self.lock = threading.Lock()

    def _bash(self, step: int, call: int) -> dict[str, Any]:
        size = self.cfg["step_chars"]
        command = f"yes 'filler line {step:03d}-{call:02d} lorem ipsum' | head -c {size}"
        return {
            "type": "tool_use",
            "id": f"toolu_fake{step:04d}{call:02d}",
            "name": "Bash",
            "input": {"command": command, "description": "Print filler"},
        }

    def answer(self, path: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            parts = [body.get("system"), body.get("tools"), body.get("messages")]
            chars = sum(len(json.dumps(p)) for p in parts if p)
            context = max(8, round(chars / self.cfg["chars_per_token"] * self.cfg["usage_scale"]))
            content: list[dict[str, Any]]
            if COMPACTION_RE.search(last_text(body)):
                kind = "compaction"
                content = [{"type": "text", "text": "<summary>Printed filler lines.</summary>"}]
            elif self.steps_done < self.cfg["steps"] and body.get("tools"):
                kind = "step"
                self.steps_done += 1
                calls = self.cfg["bursts"].get(str(self.steps_done), self.cfg["parallel"])
                content = [self._bash(self.steps_done, i) for i in range(calls)]
            else:
                kind = "final"
                content = [{"type": "text", "text": "DONE"}]
            read = min(self.cached, context - 4) if kind != "compaction" else 0
            usage = {
                "input_tokens": 4,
                "cache_read_input_tokens": read,
                "cache_creation_input_tokens": context - 4 - read,
                "output_tokens": self.cfg["output_tokens"],
            }
            self.cached = context - 4
            index = len(self.requests)
            self.requests.append(
                {
                    "index": index,
                    "path": path,
                    "headers": {k: headers[k] for k in LOGGED_HEADERS if k in headers},
                    "kind": kind,
                    "context_tokens": context,
                    "usage": usage,
                    "body": body,
                }
            )
        return {
            "id": f"msg_fake{index:04d}",
            "type": "message",
            "role": "assistant",
            "model": body.get("model"),
            "content": content,
            "stop_reason": "tool_use" if kind == "step" else "end_turn",
            "stop_sequence": None,
            "usage": usage,
        }


def stream_events(message: dict[str, Any]) -> list[dict[str, Any]]:
    opening = {**message, "content": [], "stop_reason": None}
    opening["usage"] = {**message["usage"], "output_tokens": 1}
    events: list[dict[str, Any]] = [{"type": "message_start", "message": opening}]
    for i, block in enumerate(message["content"]):
        if block["type"] == "tool_use":
            start = {**block, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        else:
            start = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": block["text"]}
        events += [
            {"type": "content_block_start", "index": i, "content_block": start},
            {"type": "content_block_delta", "index": i, "delta": delta},
            {"type": "content_block_stop", "index": i},
        ]
    return [
        *events,
        {
            "type": "message_delta",
            "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
            "usage": message["usage"],
        },
        {"type": "message_stop"},
    ]


def make_handler(model: FakeModel, other: list[str]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _not_found(self) -> None:
            other.append(f"{self.command} {self.path}")
            error = {"type": "error", "error": {"type": "not_found_error", "message": "fake"}}
            self._send(404, "application/json", json.dumps(error).encode())

        do_GET = do_HEAD = _not_found

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length", 0)))
            if self.path.split("?")[0] != "/v1/messages":
                return self._not_found()
            body = json.loads(raw)
            headers = {k.lower(): v for k, v in self.headers.items()}
            message = model.answer(self.path, headers, body)
            if model.cfg["fail_compaction"] and model.requests[-1]["kind"] == "compaction":
                error = {"type": "invalid_request_error", "message": "fake compaction failure"}
                reply = json.dumps({"type": "error", "error": error}).encode()
                return self._send(400, "application/json", reply)
            if not body.get("stream"):
                return self._send(200, "application/json", json.dumps(message).encode())
            events = stream_events(message)
            data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
            return self._send(200, "text/event-stream", data.encode())

    return Handler


def main() -> None:
    model = FakeModel(json.loads(sys.argv[1]))
    other: list[str] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(model, other))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {**os.environ, "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}"}
    done = subprocess.run(
        sys.argv[2:], env=env, capture_output=True, text=True, timeout=model.cfg["timeout_s"]
    )
    report = {
        "exit_code": done.returncode,
        "stdout": done.stdout.splitlines(),
        "stderr": done.stderr[-4000:],
        "requests": model.requests,
        "other_requests": other,
    }
    json.dump(report, sys.stdout)


if __name__ == "__main__":
    main()
