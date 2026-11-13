#!/usr/bin/env python3
"""Pixin dashboard gate: a default-deny filter in front of the Hermes dashboard.

The Hermes dashboard (v0.22.5) is a full admin console: it can read and change API keys and .env, read and
write files anywhere, download a backup of the whole data folder, add MCP servers, install plugins, change
config and open a chat terminal. This gate sits between the internet and the dashboard (which listens on
127.0.0.1 only) and lets through ONLY a short list of read-only pages and calls. Everything else is refused
with HTTP 403 before the dashboard ever sees it, even for a logged-in user.

Also:
  - every WebSocket / Upgrade request is refused (the chat terminal, live events, audio);
  - odd paths are refused (percent-encoding, "..", "//", backslash, ";", control characters);
  - one request per connection; no chunked request bodies; bodies are size-capped;
  - X-Forwarded-* headers from the client are dropped and replaced (the dashboard trusts them from us);
  - responses are scanned and the VALUE of any secret (every API-key-like environment variable and everything
    in the .env file, the dashboard password and its signing secret) is replaced by *** (defence in depth in case
    an allowed call ever echoes one).
Standard library only.
"""
import gzip
import http.client
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 256 * 1024
MAX_RESPONSE = 32 * 1024 * 1024
SECRET_NAME_RE = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIAL|AUTH", re.I)
TEXT_TYPE_RE = re.compile(r"^(text/|application/(json|javascript|x-javascript|xml|x-ndjson)|image/svg)", re.I)
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
              "transfer-encoding", "upgrade", "content-length"}
STRIP_FROM_CLIENT = {"x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-prefix",
                     "x-forwarded-port", "forwarded", "x-real-ip", "true-client-ip", "via", "accept-encoding"}

SID = r"[A-Za-z0-9_.:-]{1,128}"

# (method, regex on the path). Matched with fullmatch. HEAD is treated as GET.
ALLOW = [
    # --- the login and session endpoints of the dashboard itself
    ("GET", r"/auth/login"), ("GET", r"/auth/callback"), ("GET", r"/api/auth/me"), ("GET", r"/api/auth/providers"),
    ("POST", r"/auth/password-login"), ("POST", r"/auth/logout"),
    # --- liveness and system
    ("GET", r"/api/(status|health|health/idle|system/stats)"),
    # --- read-only pages
    ("GET", r"/api/analytics/(models|usage)"),
    ("GET", r"/api/sessions"), ("GET", r"/api/sessions/(stats|search|empty/count)"),
    ("GET", r"/api/sessions/%s" % SID),
    ("GET", r"/api/sessions/%s/(messages|messages/around|timeline|export|latest-descendant)" % SID),
    ("GET", r"/api/logs"),
    ("GET", r"/api/skills"), ("GET", r"/api/skills/content"),
    ("GET", r"/api/cron/jobs"), ("GET", r"/api/cron/jobs/%s" % SID), ("GET", r"/api/cron/jobs/%s/runs" % SID),
    ("GET", r"/api/model/(info|options|auxiliary|recommended-default)"),
    ("GET", r"/api/tools/toolsets"),
    ("GET", r"/api/profiles"), ("GET", r"/api/profiles/active"),
    ("GET", r"/api/memory"),
    ("GET", r"/api/config"), ("GET", r"/api/config/(defaults|schema)"),
    # --- looks only
    ("GET", r"/api/dashboard/(themes|plugins|font)"),
    ("PUT", r"/api/dashboard/(theme|font)"),
]
ALLOW_RE = [(m, re.compile(p)) for m, p in ALLOW]

# GET of any path outside /api/ and /auth/ is the dashboard's own web page and its static files. These are not:
DENY_NON_API = re.compile(r"/(docs|redoc|openapi\.json)(/.*)?")


def log(msg):
    print("[pixin-dashboard-gate] " + msg, flush=True)


def clean_path(raw):
    """Returns (path, query) or None if the request target looks like a trick."""
    if not raw or not raw.startswith("/") or raw.startswith("//"):
        return None
    path, _, query = raw.partition("?")
    if any(c in path for c in ("%", "\\", ";", "#", "\x00")) or ".." in path or "//" in path:
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in raw):
        return None
    if len(raw) > 4096:
        return None
    return path, query


def decide(method, path):
    """(allowed, reason). Default deny."""
    m = "GET" if method == "HEAD" else method
    for am, rx in ALLOW_RE:
        if am == m and rx.fullmatch(path):
            return True, "allowed"
    if m == "GET" and not path.startswith(("/api/", "/auth/")) and not DENY_NON_API.fullmatch(path):
        return True, "web page or static file"
    return False, "not on the allowed list"


# ---------------------------------------------------------------------------
# Secrets to scrub from responses
# ---------------------------------------------------------------------------

def parse_env_file(path):
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, _, val = line.partition("=")
                if name.startswith("export "):
                    name = name[7:]
                val = val.strip().strip("\"'")
                if val:
                    out.append((name.strip(), val))
    except OSError:
        pass
    return out


def collect_secrets(env=None, env_file=None, extra=()):
    env = os.environ if env is None else env
    vals = set()
    for name, val in env.items():
        if SECRET_NAME_RE.search(name) and len(val) >= 8:
            vals.add(val)
    for name, val in parse_env_file(env_file or os.path.join(env.get("HERMES_HOME", "/opt/data"), ".env")):
        if len(val) >= 8:
            vals.add(val)
    for v in extra:
        if v and len(v) >= 8:
            vals.add(v)
    variants = set()
    for v in vals:
        variants.add(v)
        j = json.dumps(v)[1:-1]
        if j != v:
            variants.add(j)
    return sorted(variants, key=len, reverse=True)


def scrub(body, secrets):
    for s in secrets:
        b = s.encode("utf-8")
        if b in body:
            body = body.replace(b, b"***")
    return body


class Secrets:
    def __init__(self, env_file=None, extra_names=()):
        self.env_file = env_file
        self.extra_names = extra_names
        self.lock = threading.Lock()
        self.values = collect_secrets(env_file=env_file)
        self.at = time.time()

    def get(self):
        with self.lock:
            if time.time() - self.at > 60:
                self.values = collect_secrets(env_file=self.env_file)
                self.at = time.time()
            return self.values


# ---------------------------------------------------------------------------
# The proxy
# ---------------------------------------------------------------------------

def make_handler(upstream_host, upstream_port, secrets):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"      # one request per connection: no request smuggling, no pipelining
        server_version = "PixinGate"
        sys_version = ""

        def log_message(self, *a):
            pass

        def _refuse(self, code, why):
            body = json.dumps({"error": "blocked by Pixin", "detail": why}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _handle(self):
            method = self.command
            if method not in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
                return self._refuse(405, "method not allowed")
            cp = clean_path(self.path)
            if cp is None:
                log("BLOCKED %s (odd path)" % method)
                return self._refuse(403, "request path refused")
            path, query = cp
            if self.headers.get("Upgrade") or "upgrade" in (self.headers.get("Connection") or "").lower():
                log("BLOCKED %s %s (websocket/upgrade)" % (method, path))
                return self._refuse(403, "websockets are not available through this gate")
            if self.headers.get("Transfer-Encoding"):
                return self._refuse(411, "chunked request bodies are not accepted")
            if not self.headers.get("Host"):
                return self._refuse(400, "no Host header")
            ok, why = decide(method, path)
            if not ok:
                log("BLOCKED %s %s (%s)" % (method, path, why))
                return self._refuse(403, "this part of the dashboard is switched off for Pixin (%s)" % why)
            length = 0
            body = None
            if method in ("POST", "PUT", "PATCH", "DELETE"):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return self._refuse(400, "bad Content-Length")
                if length < 0 or length > MAX_BODY:
                    return self._refuse(413, "request body too large")
                body = self.rfile.read(length) if length else b""
            return self._forward(method, path, query, body)

        def _forward(self, method, path, query, body):
            fwd = {}
            for k, v in self.headers.items():
                lk = k.lower()
                if lk in HOP_BY_HOP or lk in STRIP_FROM_CLIENT:
                    continue
                fwd[k] = v
            # the dashboard trusts X-Forwarded-* from us (loopback), so WE set them, from what the platform edge told us
            client_xff = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip()
            fwd["X-Forwarded-For"] = client_xff or self.client_address[0]
            proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            fwd["X-Forwarded-Proto"] = "https" if proto == "https" else "http"
            fwd["Accept-Encoding"] = "identity"
            fwd["Connection"] = "close"
            if body is not None:
                fwd["Content-Length"] = str(len(body))
            target = path + ("?" + query if query else "")
            try:
                conn = http.client.HTTPConnection(upstream_host, upstream_port, timeout=60)
                conn.request(method, target, body=body, headers=fwd)
                resp = conn.getresponse()
                data = resp.read(MAX_RESPONSE + 1)
            except Exception as err:
                log("upstream error on %s %s: %s" % (method, path, type(err).__name__))
                return self._refuse(502, "the dashboard did not answer")
            if len(data) > MAX_RESPONSE:
                return self._refuse(502, "response too large")
            ctype = resp.getheader("Content-Type") or ""
            headers = [(k, v) for k, v in resp.getheaders() if k.lower() not in HOP_BY_HOP]
            enc = (resp.getheader("Content-Encoding") or "").lower()
            if TEXT_TYPE_RE.match(ctype):
                if enc == "gzip":
                    try:
                        data = gzip.decompress(data)
                    except Exception:
                        return self._refuse(502, "unreadable response")
                    headers = [(k, v) for k, v in headers if k.lower() != "content-encoding"]
                elif enc and enc != "identity":
                    return self._refuse(502, "response could not be checked for secrets")
                data = scrub(data, secrets.get())
            self.send_response(resp.status, resp.reason)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(data)

        do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _handle

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True


def serve(listen_host, listen_port, upstream_host="127.0.0.1", upstream_port=9119, secrets=None):
    secrets = secrets or Secrets()
    return Server((listen_host, listen_port), make_handler(upstream_host, upstream_port, secrets))


def main():
    listen = int(os.environ.get("PIXIN_DASHBOARD_GATE_PORT", "9120"))
    upstream = int(os.environ.get("PIXIN_DASHBOARD_UPSTREAM_PORT", "9119"))
    srv = serve("0.0.0.0", listen, "127.0.0.1", upstream)
    log("listening on :%d, forwarding allowed requests to 127.0.0.1:%d; everything else is refused" % (listen, upstream))
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
