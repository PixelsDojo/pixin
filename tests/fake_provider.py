#!/usr/bin/env python3
"""A tiny OpenAI-compatible model server for tests and the local gate check. No keys, no internet.

Each server has its OWN configuration (so several can run in one process or one gate run):
  key         required bearer key ("" = none)
  models      list of model ids it offers
  log         path of a JSONL file; every chat request appends one line (shared files are fine)
  name        a label written into each log line
  delay       seconds to wait before every chat answer (a slow provider)
  rate_limit  model ids that always answer HTTP 429 (a free tier with no quota for a new model)
  rate_limit_detail  the message sent with that 429 (default: a "no quota for this model" message)
  model_errors  {model id: (http status, JSON body)}  that model always answers this (a refusal, a 404...)
  list_error    (http status, JSON body or text)  the model list itself fails (a rejected key...)
  block_ua      refuse (403 "error code: 1010", like Cloudflare) any client whose User-Agent starts with this
  empty       model ids that answer with empty content (a reasoning model that ran out of tokens)
  openrouter  list models the way OpenRouter does (":free" ids with zero price, plus paid ids)

It answers the probe's canary prompts correctly, calls save_note when asked to, and otherwise replies
"Hello from the fake model". Every chat request's tool names, model and a few facts about its system
prompt are logged, so a test can prove exactly what Pixin sent to the model.
"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def reply_for(prompt):
    low = prompt.lower()
    if "zorblax pot" in low:
        return "Zorblax Pot is crafted at the Fizzwick Table. It needs 3 Quibble Stones and 2 Mazz Nuts and level 7."
    if "wibble axe" in low:
        return "Buy the Wibble Axe first because it costs 120 coins and needs level 5. The Grommet Axe is too far off."
    return "Hello from the fake model."


def make_handler(cfg):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, obj):
            if isinstance(obj, str):                      # a plain-text page (Cloudflare's "error code: 1010")
                raw, ctype = obj.encode(), "text/plain; charset=UTF-8"
            else:
                raw, ctype = json.dumps(obj).encode(), "application/json"
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _blocked(self):
            """A Cloudflare-style refusal of clients with Python's default User-Agent (cfg block_ua)."""
            return cfg["block_ua"] and self.headers.get("User-Agent", "").startswith(cfg["block_ua"])

        def _authed(self):
            return not cfg["key"] or self.headers.get("Authorization") == "Bearer " + cfg["key"]

        def do_GET(self):
            if self._blocked():
                return self._json(403, "error code: 1010")
            if not self._authed():
                return self._json(401, {"error": {"message": "bad key"}})
            if self.path.split("?")[0].rstrip("/").endswith("/models"):
                if cfg["list_error"]:
                    return self._json(cfg["list_error"][0], cfg["list_error"][1])
                data = []
                for i, m in enumerate(cfg["models"]):
                    item = {"id": m, "created": 1760000000 + i}
                    if cfg["openrouter"]:
                        paid = not m.endswith(":free")
                        item["pricing"] = {"prompt": "0.000002" if paid else "0", "completion": "0.000006" if paid else "0"}
                        item["architecture"] = {"input_modalities": ["text"], "output_modalities": ["text"]}
                        item["context_length"] = 131072
                    data.append(item)
                return self._json(200, {"data": data})
            self._json(404, {"error": {"message": "not found"}})

        def do_POST(self):
            if self._blocked():
                return self._json(403, "error code: 1010")
            if not self._authed():
                return self._json(401, {"error": {"message": "bad key"}})
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if not self.path.endswith("/chat/completions"):
                return self._json(404, {"error": {"message": "not found"}})
            model = body.get("model")
            msgs = body.get("messages") or []
            last = ""
            for m in reversed(msgs):
                if m.get("role") == "user":
                    c = m.get("content")
                    last = c if isinstance(c, str) else json.dumps(c)
                    break
            tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
            system = " ".join(m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
                              for m in msgs if m.get("role") == "system")
            if cfg["log"]:
                with open(cfg["log"], "a") as fh:
                    fh.write(json.dumps({
                        "ts": round(time.time(), 2), "ua": self.headers.get("User-Agent", "")[:40],
                        "server": cfg["name"], "model": model, "tools": tools, "last_user": last[:200],
                        "soul_in_system": "never expose a secret" in system.lower(),
                        "system_chars": len(system),
                        "skills_in_system": "available_skills" in system.lower() or "skill_view" in system.lower(),
                    }) + "\n")
            if cfg["system_dump"] and tools:
                with open(cfg["system_dump"], "w") as fh:
                    fh.write(system)
            if cfg["delay"]:
                time.sleep(cfg["delay"])
            if model in cfg["model_errors"]:
                code, err_body = cfg["model_errors"][model]
                return self._json(code, err_body)
            if model in cfg["rate_limit"]:
                return self._json(429, {"error": {"message": cfg["rate_limit_detail"]}})
            message = {"role": "assistant", "content": reply_for(last)}
            finish = "stop"
            if model in cfg["empty"]:
                message = {"role": "assistant", "content": ""}
            elif "save_note" in tools and "save_note tool" in last:
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "save_note", "arguments": json.dumps({"text": "Quibble Stones are blue"})}}]}
                finish = "tool_calls"
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = {"id": "c1", "object": "chat.completion.chunk", "model": model,
                         "choices": [{"index": 0, "delta": dict(message), "finish_reason": None}]}
                fin = {"id": "c1", "object": "chat.completion.chunk", "model": model,
                       "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
                usage = {"id": "c1", "object": "chat.completion.chunk", "model": model, "choices": [],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
                for obj in (chunk, fin, usage):
                    self.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            self._json(200, {"id": "c1", "object": "chat.completion", "model": model,
                             "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                             "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
    return Handler


def serve(port=0, key="", models=("fake-large-70b", "fake-small-8b"), log="", name="fake", delay=0.0,
          rate_limit=(), empty=(), openrouter=False, system_dump="",
          rate_limit_detail="quota exceeded for this model, limit: 0", model_errors=None, list_error=None, block_ua=""):
    cfg = {"key": key, "models": list(models), "log": log, "name": name, "delay": float(delay),
           "rate_limit": set(rate_limit), "empty": set(empty), "openrouter": bool(openrouter),
           "system_dump": system_dump, "rate_limit_detail": rate_limit_detail,
           "model_errors": dict(model_errors or {}), "list_error": list_error, "block_ua": block_ua}
    return ThreadingHTTPServer(("0.0.0.0", port), make_handler(cfg))


def split(v):
    return [x for x in (v or "").split(",") if x]


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    e = os.environ.get
    serve(port, key=e("FAKE_KEY", ""), models=split(e("FAKE_MODELS", "fake-large-70b,fake-small-8b")),
          log=e("FAKE_LOG", ""), name=e("FAKE_NAME", "fake"), delay=float(e("FAKE_DELAY", "0")),
          rate_limit=split(e("FAKE_429_MODELS")), empty=split(e("FAKE_EMPTY_MODELS")),
          openrouter=e("FAKE_OPENROUTER") == "1", system_dump=e("FAKE_SYSTEM_DUMP", ""),
          rate_limit_detail=e("FAKE_429_DETAIL", "quota exceeded for this model, limit: 0"),
          block_ua=e("FAKE_BLOCK_UA", "")).serve_forever()
