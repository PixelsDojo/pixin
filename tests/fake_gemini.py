#!/usr/bin/env python3
"""A fake Gemini API for the transcript method D: python3 tests/fake_gemini.py <port> [video_seconds]
POST /v1beta/models/<model>:generateContent. Checks the key header, that the video address is sent as fileData, the start/end offsets and LOW media resolution,
then answers a transcript for the requested range of a fake video (Luke/Heidi/Guest), 'offset out of range' past the end."""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "gemini_test_key_0123456789abcdef"
URL = "https://www.youtube.com/watch?v=ETJkFMB490E"


def make(port=0, video_s=2400, models=("gemini-3.5-flash-lite",)):
    state = {"calls": [], "bad": 0, "rate_once": False, "rate_sent": 0, "fail_video": False, "video_s": video_s, "models": list(models)}
    lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/_state":
                return self._json({"calls": state["calls"], "bad": state["bad"]})
            if self.path.startswith("/v1beta/models") and "key=" not in self.path:
                return self._json({"models": [{"name": "models/" + m, "supportedGenerationMethods": ["generateContent"]} for m in state["models"]]
                                   + [{"name": "models/gemini-3.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]}]})
            self._json({}, 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            m = self.path.split("/models/")[-1].split(":")[0] if "/models/" in self.path else ""
            if self.headers.get("x-goog-api-key") != KEY or "key=" in self.path:
                state["bad"] += 1
                return self._json({"error": {"message": "API key not valid"}}, 403)
            if m in state.get("retired", []):
                return self._json({"error": {"message": "models/%s is no longer available to new users. Please update your code to use models/gemini-3.8-flash" % m}}, 404)
            if m not in state["models"]:
                return self._json({"error": {"message": "models/%s is not found for API version v1beta" % m}}, 404)
            if state.get("busy", {}).get(m):                                 # {model: how many 503s to answer; -1 = always}
                with lock:
                    if state["busy"][m] > 0:
                        state["busy"][m] -= 1
                    state["calls"].append({"model": m, "busy": True})
                return self._json({"error": {"code": 503, "message": "This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later."}}, 503)
            part = body["contents"][0]["parts"][0]
            meta = part.get("videoMetadata") or {}
            start, end = int(meta.get("startOffset", "0s").rstrip("s")), int(meta.get("endOffset", "0s").rstrip("s"))
            with lock:
                state["calls"].append({"model": m, "uri": part["fileData"]["fileUri"], "start": start, "end": end,
                                       "res": (body.get("generationConfig") or {}).get("mediaResolution"), "prompt": part and body["contents"][0]["parts"][1]["text"][:60]})
            if state["fail_video"]:
                return self._json({"error": {"message": "Failed to fetch the video: it is private or unavailable"}}, 400)
            if state["rate_once"] and not state["rate_sent"]:
                state["rate_sent"] = 1
                return self._json({"error": {"message": "Resource exhausted. Please retry in 1s.", "details": [{"retryDelay": "1s"}]}}, 429)
            if start >= state["video_s"]:
                return self._json({"error": {"message": "The start offset is out of range for this video's duration"}}, 400)
            last = min(end, state["video_s"]) - start
            lines = []
            for t in range(5, last, 60):
                who = ("Luke", "Heidi", "Guest 1")[(t // 60) % 3]
                lines.append("[%02d:%02d] %s: This is what was said at minute %d of this clip." % (t // 60, t % 60, who, t // 60))
            return self._json({"candidates": [{"content": {"parts": [{"text": "\n\n".join(lines)}]}, "finishReason": "STOP"}], "usageMetadata": {"totalTokenCount": 1000 + len(lines)}})

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    return srv, state


if __name__ == "__main__":
    srv, _ = make(int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 2400)
    srv.serve_forever()
