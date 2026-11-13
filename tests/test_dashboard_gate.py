"""Tests for pixin/dashboard_gate.py (the default-deny filter in front of the Hermes dashboard).
Standard library only. Run with the rest:  python3 -m unittest discover -s tests"""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))

import dashboard_gate as dg  # noqa: E402

# Everything a logged-in dashboard user could do that must NEVER get through
MUST_BLOCK = [
    ("GET", "/api/env"), ("PUT", "/api/env"), ("DELETE", "/api/env"), ("POST", "/api/env/reveal"),
    ("GET", "/api/config/raw"), ("PUT", "/api/config/raw"), ("PUT", "/api/config"),
    ("GET", "/api/files"), ("GET", "/api/files/read"), ("GET", "/api/files/download"), ("POST", "/api/files/upload"),
    ("DELETE", "/api/files"), ("GET", "/api/fs/read-text"), ("POST", "/api/fs/write-text"), ("GET", "/api/fs/list"),
    ("GET", "/api/fs/download"), ("GET", "/api/ops/backup/download"), ("POST", "/api/ops/backup"),
    ("POST", "/api/ops/import"), ("POST", "/api/ops/dump"), ("POST", "/api/ops/debug-share"),
    ("POST", "/api/ops/doctor"), ("POST", "/api/ops/security-audit"),
    ("GET", "/api/credentials/pool"), ("POST", "/api/credentials/pool"), ("DELETE", "/api/credentials/pool/openai/0"),
    ("GET", "/api/providers/oauth"), ("POST", "/api/providers/validate"), ("POST", "/api/providers/custom-endpoints"),
    ("GET", "/api/mcp/servers"), ("POST", "/api/mcp/servers"), ("PUT", "/api/mcp/servers"),
    ("POST", "/api/mcp/catalog/install"),
    ("POST", "/api/dashboard/agent-plugins/install"), ("POST", "/api/dashboard/agent-plugins/activate"),
    ("POST", "/api/hermes/update"), ("POST", "/api/gateway/restart"), ("POST", "/api/gateway/stop"),
    ("POST", "/api/model/set"), ("PUT", "/api/model/moa"), ("PUT", "/api/tools/toolsets/web"),
    ("PUT", "/api/tools/terminal/backend"), ("PUT", "/api/tools/toolsets/terminal/env"),
    ("POST", "/api/cron/jobs"), ("PUT", "/api/cron/jobs/abc"), ("POST", "/api/cron/jobs/abc/trigger"),
    ("POST", "/api/cron/fire"), ("DELETE", "/api/cron/jobs/abc"),
    ("POST", "/api/skills"), ("PUT", "/api/skills/content"), ("PUT", "/api/skills/toggle"),
    ("PUT", "/api/profiles/default/soul"), ("GET", "/api/profiles/default/soul"), ("POST", "/api/profiles"),
    ("DELETE", "/api/sessions/abc"), ("PATCH", "/api/sessions/abc"), ("POST", "/api/sessions/import"),
    ("POST", "/api/sessions/prune"), ("DELETE", "/api/sessions/empty"),
    ("GET", "/api/messaging/platforms"), ("PUT", "/api/messaging/platforms/telegram"),
    ("GET", "/api/webhooks"), ("POST", "/api/webhooks"), ("GET", "/api/pairing"),
    ("GET", "/api/git/status"), ("POST", "/api/git/review/push"),
    ("POST", "/api/profiles/default/open-terminal"), ("POST", "/api/memory/reset"),
    ("GET", "/api/plugins/kanban/board"), ("GET", "/api/local-models/status"),
    ("GET", "/docs"), ("GET", "/openapi.json"), ("GET", "/redoc"),
    ("OPTIONS", "/api/status"),
]

MUST_ALLOW = [
    ("GET", "/"), ("GET", "/sessions"), ("GET", "/assets/index-abc123.js"), ("GET", "/favicon.ico"),
    ("GET", "/auth/login"), ("POST", "/auth/password-login"), ("POST", "/auth/logout"), ("GET", "/api/auth/me"),
    ("GET", "/api/status"), ("HEAD", "/api/status"), ("GET", "/api/health"), ("GET", "/api/system/stats"),
    ("GET", "/api/analytics/usage"), ("GET", "/api/sessions"), ("GET", "/api/sessions/search"),
    ("GET", "/api/sessions/20261113_abc-123/messages"), ("GET", "/api/sessions/20261113_abc-123/export"),
    ("GET", "/api/logs"), ("GET", "/api/skills"), ("GET", "/api/cron/jobs"), ("GET", "/api/model/info"),
    ("GET", "/api/tools/toolsets"), ("GET", "/api/config"), ("GET", "/api/config/schema"), ("GET", "/api/memory"),
    ("PUT", "/api/dashboard/theme"),
]


class FakeUpstream:
    """Stands in for the dashboard on 127.0.0.1: records the requests it gets."""

    def __init__(self):
        self.seen = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                outer.seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})
                if self.path.startswith("/api/leaky"):
                    payload = json.dumps({"note": "your key is sk-or-THE-SECRET-VALUE-123456 ok",
                                          "plain": "THE-ENV-FILE-VALUE-987654"}).encode()
                    ctype = "application/json"
                elif self.path.startswith("/img"):
                    payload, ctype = b"\x89PNG sk-or-THE-SECRET-VALUE-123456", "image/png"
                else:
                    payload, ctype = json.dumps({"ok": True, "path": self.path}).encode(), "application/json"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Set-Cookie", "session=abc; HttpOnly")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _any

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class GateTests(unittest.TestCase):
    def setUp(self):
        self.up = FakeUpstream()
        self.tmp = tempfile.mkdtemp()
        env_file = os.path.join(self.tmp, ".env")
        open(env_file, "w").write("# comment\nSOME_NAME=THE-ENV-FILE-VALUE-987654\nSHORT=abc\n")
        self.old = dict(os.environ)
        os.environ["OPENROUTER_API_KEY"] = "sk-or-THE-SECRET-VALUE-123456"
        os.environ["HERMES_DASHBOARD_BASIC_AUTH_PASSWORD"] = "dashboard-password-abcdefghij"
        os.environ["HERMES_HOME"] = self.tmp
        self.gate = dg.serve("127.0.0.1", 0, "127.0.0.1", self.up.port, secrets=dg.Secrets(env_file=env_file))
        self.port = self.gate.server_address[1]
        threading.Thread(target=self.gate.serve_forever, daemon=True).start()

    def tearDown(self):
        self.gate.shutdown()
        self.gate.server_close()
        self.up.close()
        os.environ.clear()
        os.environ.update(self.old)

    def req(self, method, path, body=None, headers=None, raw_target=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": "pixin-dashboard.example"}
        h.update(headers or {})
        conn.putrequest(method, raw_target or path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            conn.putheader(k, v)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, dict(r.getheaders()), data

    # ---- default deny ----------------------------------------------------------------------------------------
    def test_everything_dangerous_is_refused_and_never_reaches_the_dashboard(self):
        for method, path in MUST_BLOCK:
            status, _, data = self.req(method, path, body=b"{}" if method in ("POST", "PUT", "PATCH", "DELETE") else None)
            self.assertEqual(status, 403, "%s %s" % (method, path))
            self.assertIn(b"blocked by Pixin", data)
        self.assertEqual(self.up.seen, [])

    def test_the_read_only_pages_get_through(self):
        for method, path in MUST_ALLOW:
            status, _, _ = self.req(method, path, body=b"{}" if method in ("POST", "PUT") else None)
            self.assertEqual(status, 200, "%s %s" % (method, path))
        self.assertEqual(len(self.up.seen), len(MUST_ALLOW))

    def test_an_unknown_api_path_is_refused(self):
        for path in ("/api/anything-new", "/api/sessions/abc/mutation-snapshot", "/api/env/", "/api/ENV", "/api/config/raw/x"):
            self.assertEqual(self.req("GET", path)[0], 403, path)

    # ---- path tricks ------------------------------------------------------------------------------------------
    def test_odd_paths_are_refused(self):
        for target in ("/api/%65nv", "/api/status/../env", "//api/env", "/api//env", "/api\\env", "/api/status;x=1",
                       "/api/sessions/%2e%2e/env", "api/status", "/api/st\x01atus", "/" + "a" * 5000):
            try:
                status = self.req("GET", target, raw_target=target)[0]
            except (http.client.HTTPException, ValueError, OSError):
                continue          # the client itself refused to send it: fine
            self.assertEqual(status, 403, repr(target))
        self.assertEqual(self.up.seen, [])

    def test_query_strings_are_allowed_on_allowed_paths_only(self):
        self.assertEqual(self.req("GET", "/api/sessions?q=hello%20world&limit=5", raw_target="/api/sessions?q=hello%20world&limit=5")[0], 200)
        self.assertEqual(self.req("GET", "/api/env?x=/api/status", raw_target="/api/env?x=/api/status")[0], 403)

    # ---- websockets, bodies ---------------------------------------------------------------------------------------
    def test_every_upgrade_request_is_refused(self):
        for path in ("/api/pty", "/api/ws", "/api/events", "/api/status", "/"):
            status, _, data = self.req("GET", path, headers={"Upgrade": "websocket", "Connection": "Upgrade"})
            self.assertEqual(status, 403, path)
        self.assertEqual(self.up.seen, [])

    def test_chunked_and_oversized_bodies_are_refused(self):
        self.assertEqual(self.req("POST", "/auth/password-login", body=b"{}", headers={"Transfer-Encoding": "chunked"})[0], 411)
        self.assertEqual(self.req("POST", "/auth/password-login", body=b"x" * (dg.MAX_BODY + 1))[0], 413)
        self.assertEqual(self.up.seen, [])

    def test_a_request_without_a_host_header_is_refused(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("GET", "/api/status", skip_host=True, skip_accept_encoding=True)
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 400)

    # ---- forwarded headers -------------------------------------------------------------------------------------------
    def test_forwarded_headers_from_the_client_are_replaced(self):
        self.req("GET", "/api/status", headers={"X-Forwarded-For": "6.6.6.6, 9.9.9.9", "X-Forwarded-Proto": "https",
                                                "X-Forwarded-Host": "evil.example", "X-Real-IP": "1.1.1.1",
                                                "Forwarded": "for=2.2.2.2", "X-Forwarded-Prefix": "/x"})
        h = {k.lower(): v for k, v in self.up.seen[0]["headers"].items()}
        self.assertEqual(h["x-forwarded-for"], "9.9.9.9")          # only the right-most (the platform edge's) entry
        self.assertEqual(h["x-forwarded-proto"], "https")
        for gone in ("x-forwarded-host", "x-real-ip", "forwarded", "x-forwarded-prefix"):
            self.assertNotIn(gone, h)
        self.assertEqual(h["host"], "pixin-dashboard.example")
        self.assertEqual(h["accept-encoding"], "identity")

    def test_without_a_platform_header_the_protocol_is_plain_http_and_the_peer_is_the_client(self):
        self.req("GET", "/api/status")
        h = {k.lower(): v for k, v in self.up.seen[0]["headers"].items()}
        self.assertEqual(h["x-forwarded-proto"], "http")
        self.assertEqual(h["x-forwarded-for"], "127.0.0.1")

    def test_cookies_and_bodies_pass_through(self):
        status, headers, _ = self.req("POST", "/auth/password-login", body=b'{"username":"u","password":"p"}',
                                      headers={"Cookie": "a=b", "Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(self.up.seen[0]["body"], b'{"username":"u","password":"p"}')
        self.assertEqual(self.up.seen[0]["headers"]["Cookie"], "a=b")
        self.assertIn("session=abc", headers.get("Set-Cookie", ""))

    # ---- secret scrubbing ----------------------------------------------------------------------------------------------
    def test_secret_values_are_scrubbed_from_text_and_json_and_content_length_is_recomputed(self):
        status, headers, data = self.req("GET", "/api/status")      # allowed, normal
        status, headers, data = self.req("GET", "/api/sessions?leaky=1", raw_target="/api/sessions?leaky=1")
        self.assertEqual(status, 200)
        # the fake only leaks on /api/leaky...: hit that path through a temporary allow
        dg.ALLOW_RE.append(("GET", dg.re.compile(r"/api/leaky")))
        try:
            status, headers, data = self.req("GET", "/api/leaky")
        finally:
            dg.ALLOW_RE.pop()
        self.assertEqual(status, 200)
        self.assertNotIn(b"THE-SECRET-VALUE", data)
        self.assertNotIn(b"THE-ENV-FILE-VALUE", data)
        self.assertIn(b"***", data)
        self.assertEqual(int(headers["Content-Length"]), len(data))
        self.assertTrue(json.loads(data))                           # still valid JSON

    def test_binary_responses_are_left_alone(self):
        dg.ALLOW_RE.append(("GET", dg.re.compile(r"/img")))
        try:
            status, _, data = self.req("GET", "/img")
        finally:
            dg.ALLOW_RE.pop()
        self.assertIn(b"THE-SECRET-VALUE", data)    # an image is not scanned (and is not text)

    def test_collect_secrets_covers_env_names_env_file_and_the_dashboard_password(self):
        env = {"OPENROUTER_API_KEY": "sk-or-AAAAAAAAAA", "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD": "pw-BBBBBBBBBBBB",
               "HERMES_DASHBOARD_BASIC_AUTH_SECRET": "sig-CCCCCCCCCC", "API_SERVER_KEY": "api-DDDDDDDDDD",
               "TZ": "Africa/Johannesburg", "PORT": "8787", "SHORT_KEY": "abc"}
        f = os.path.join(self.tmp, ".env2")
        open(f, "w").write('export FROM_FILE="file-EEEEEEEEEE"\nA=1\n')
        vals = dg.collect_secrets(env=env, env_file=f)
        for v in ("sk-or-AAAAAAAAAA", "pw-BBBBBBBBBBBB", "sig-CCCCCCCCCC", "api-DDDDDDDDDD", "file-EEEEEEEEEE"):
            self.assertIn(v, vals)
        for v in ("Africa/Johannesburg", "8787", "abc"):
            self.assertNotIn(v, vals)

    def test_upstream_down_gives_a_clean_502(self):
        self.up.close()
        self.assertEqual(self.req("GET", "/api/status")[0], 502)
        self.up = FakeUpstream()     # so tearDown can close it


class PreflightTests(unittest.TestCase):
    """The shell function that decides whether the dashboard may start at all."""

    def run_pf(self, **env):
        import subprocess
        base = {"PATH": os.environ["PATH"]}
        base.update(env)
        r = subprocess.run(["sh", "-c", ". %s; pixin_dashboard_preflight; echo \"rc=$? $PIXIN_DASH_REASON\"" %
                            os.path.join(ROOT, "pixin", "dashboard_preflight.sh")],
                           capture_output=True, text=True, env=base)
        return r.stdout.strip()

    GOOD = dict(HERMES_DASHBOARD="1", HERMES_DASHBOARD_BASIC_AUTH_USERNAME="owner",
                HERMES_DASHBOARD_BASIC_AUTH_PASSWORD="a-long-dashboard-password-1",
                HERMES_DASHBOARD_PUBLIC_URL="https://dash.example.com")

    def test_off_unless_switched_on(self):
        self.assertTrue(self.run_pf().startswith("rc=10"))
        self.assertTrue(self.run_pf(HERMES_DASHBOARD="0").startswith("rc=10"))

    def test_every_unsafe_setup_is_refused_with_a_reason(self):
        cases = [
            ({"HERMES_DASHBOARD_BASIC_AUTH_USERNAME": ""}, "USERNAME is not set"),
            ({"HERMES_DASHBOARD_BASIC_AUTH_PASSWORD": "x" * 19}, "at least 20 characters"),
            ({"HERMES_DASHBOARD_BASIC_AUTH_PASSWORD": ""}, "at least 20 characters"),
            ({"HERMES_WEBUI_PASSWORD": "a-long-dashboard-password-1"}, "must differ from HERMES_WEBUI_PASSWORD"),
            ({"HERMES_DASHBOARD_PUBLIC_URL": ""}, "PUBLIC_URL is not set"),
            ({"HERMES_DASHBOARD_PUBLIC_URL": "dash.example.com"}, "PUBLIC_URL is not set"),
            ({"HERMES_DASHBOARD_PUBLIC_URL": "http://dash.example.com"}, "https://"),
            ({"HERMES_DASHBOARD_PUBLIC_URL": "https://localhost"}, "real public domain"),
            ({"HERMES_DASHBOARD_PUBLIC_URL": "https://127.0.0.1:9120"}, "real public domain"),
            ({"HERMES_DASHBOARD_PUBLIC_URL": "https://0.0.0.0"}, "real public domain"),
        ]
        for change, why in cases:
            env = dict(self.GOOD)
            env.update(change)
            out = self.run_pf(**env)
            self.assertTrue(out.startswith("rc=11"), "%s -> %s" % (change, out))
            self.assertIn(why, out)
            self.assertNotIn("a-long-dashboard-password-1", out)       # a reason never repeats the password

    def test_a_good_setup_is_allowed(self):
        self.assertTrue(self.run_pf(**self.GOOD).startswith("rc=0"))
        env = dict(self.GOOD, HERMES_DASHBOARD_PUBLIC_URL="http://dash.example.com", PIXIN_DASHBOARD_ALLOW_HTTP="1")
        self.assertTrue(self.run_pf(**env).startswith("rc=0"))


class DecideTests(unittest.TestCase):
    def test_head_is_get(self):
        self.assertTrue(dg.decide("HEAD", "/api/status")[0])
        self.assertFalse(dg.decide("HEAD", "/api/env")[0])

    def test_static_files_and_spa_routes_are_allowed_but_not_under_api_or_auth(self):
        self.assertTrue(dg.decide("GET", "/assets/x.js")[0])
        self.assertTrue(dg.decide("GET", "/config")[0])
        self.assertFalse(dg.decide("GET", "/api/whatever")[0])
        self.assertFalse(dg.decide("GET", "/auth/whatever")[0])
        self.assertFalse(dg.decide("POST", "/config")[0])

    def test_session_ids_are_a_strict_shape(self):
        self.assertTrue(dg.decide("GET", "/api/sessions/abc_1-2.3:4")[0])
        self.assertFalse(dg.decide("GET", "/api/sessions/a b")[0])
        self.assertFalse(dg.decide("GET", "/api/sessions/" + "a" * 200)[0])

    def test_clean_path(self):
        self.assertEqual(dg.clean_path("/api/sessions?q=a%20b"), ("/api/sessions", "q=a%20b"))
        for bad in ("api/x", "//x", "/a/../b", "/a%2fb", "/a\\b", "/a;b", "/a//b", "/a\x00b", ""):
            self.assertIsNone(dg.clean_path(bad), repr(bad))


if __name__ == "__main__":
    unittest.main()
