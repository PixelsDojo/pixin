#!/usr/bin/env python3
"""A tiny OpenAI-compatible model server for tests and the local gate check. No keys, no internet.

It answers the probe's canary prompts correctly, calls save_note when asked to, and otherwise replies
"Hello from the fake model". Every chat request's tool names are appended to a log file (one JSON line)
so a test can prove exactly which tools Pixin sent to the model.
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODELS = os.environ.get("FAKE_MODELS", "fake-large-70b,fake-small-8b").split(",")
LOG = os.environ.get("FAKE_LOG", "")
KEY = os.environ.get("FAKE_KEY", "")


def reply_for(prompt):
    low = prompt.lower()
    if "zorblax pot" in low:
        return "Zorblax Pot is crafted at the Fizzwick Table. It needs 3 Quibble Stones and 2 Mazz Nuts and level 7."
    if "wibble axe" in low:
        return "Buy the Wibble Axe first because it costs 120 coins and needs level 5. The Grommet Axe is too far off."
    return "Hello from the fake model."


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authed(self):
        return not KEY or self.headers.get("Authorization") == "Bearer " + KEY

    def do_GET(self):
        if not self._authed():
            return self._json(401, {"error": {"message": "bad key"}})
        if self.path.rstrip("/").endswith("/models"):
            return self._json(200, {"data": [{"id": m, "created": 1760000000 + i} for i, m in enumerate(MODELS)]})
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        if not self._authed():
            return self._json(401, {"error": {"message": "bad key"}})
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if not self.path.endswith("/chat/completions"):
            return self._json(404, {"error": {"message": "not found"}})
        msgs = body.get("messages") or []
        last = ""
        for m in reversed(msgs):
            if m.get("role") == "user":
                c = m.get("content")
                last = c if isinstance(c, str) else json.dumps(c)
                break
        tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
        if LOG:
            with open(LOG, "a") as fh:
                system = " ".join(m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
                                  for m in msgs if m.get("role") == "system").lower()
                fh.write(json.dumps({"model": body.get("model"), "tools": tools, "last_user": last[:200],
                                     "soul_in_system": "never expose a secret" in system}) + "\n")
        message = {"role": "assistant", "content": reply_for(last)}
        finish = "stop"
        if "save_note" in tools and "save_note tool" in last:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_1", "type": "function",
                "function": {"name": "save_note", "arguments": json.dumps({"text": "Quibble Stones are blue"})}}]}
            finish = "tool_calls"
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            delta = dict(message)
            chunk = {"id": "c1", "object": "chat.completion.chunk", "model": body.get("model"),
                     "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
            fin = {"id": "c1", "object": "chat.completion.chunk", "model": body.get("model"),
                   "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
            usage = {"id": "c1", "object": "chat.completion.chunk", "model": body.get("model"), "choices": [],
                     "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
            for obj in (chunk, fin, usage):
                self.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self._json(200, {"id": "c1", "object": "chat.completion", "model": body.get("model"),
                         "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})


def serve(port):
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    return srv


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    serve(port).serve_forever()
