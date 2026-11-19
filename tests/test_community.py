"""P3a-2 release 3: community_test. Can Pixin read the community.pixels.xyz request boards from this server (no API)? Tested against local fake sites: a plain HTML board,
a JavaScript-only shell with data embedded in the page, a Cloudflare challenge, a robots.txt that forbids it, an empty shell, a site that does not answer."""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
from night import community  # noqa: E402

HOME = """<html><head><title>Pixels Community</title></head><body><nav><a href="/">Home</a> <a href="/requests">Feature requests</a> <a href="/about">About</a>
<a href="/private/admin-ideas">Idea admin</a><a href="https://other.example/ideas">Elsewhere ideas</a></nav><h1>Welcome to the Pixels community</h1>
<p>%s</p></body></html>""" % ("This is the place where players talk about the game and share ideas with the team. " * 8)
BOARD = """<html><head><title>Requests</title></head><body><h1>Feature requests</h1>
<ul><li><a href="/requests/1">Let us rename our guild after it is created</a> <span>42 votes</span></li>
<li><a href="/requests/2">Add a search box to the backpack screen</a> <span>31 votes</span></li>
<li><a href="/requests/3">Show the crop growth timer on the farm map</a> <span>17 votes</span></li>
<li><a href="/requests/4">Home</a></li></ul></body></html>"""
NEXT = {"props": {"pageProps": {"posts": [{"id": 1, "title": "Allow trading land between my own accounts", "votes": 90}, {"id": 2, "title": "More storage slots in the shed please", "votes": 40},
                                        {"id": 3, "title": "A calendar for the weekly events and tournaments", "votes": 12}]}}}
SPA = """<html><head><title>Pixels Community</title></head><body><div id="__next"></div><script id="__NEXT_DATA__" type="application/json">%s</script>
<script src="/_next/static/app.js"></script></body></html>""" % json.dumps(NEXT)
EMPTY = '<html><head><title>App</title></head><body><div id="root"></div><script src="/bundle.js"></script><noscript>You need to enable JavaScript to run this app.</noscript></body></html>'
CHALLENGE = "<html><head><title>Just a moment...</title></head><body>Checking your browser before accessing the site. Enable JavaScript and cookies to continue.</body></html>"


def site(routes, robots=None):
    """A local fake site. routes: {path: (status, content-type, body, extra headers)}. -> (server, base url, list of requested paths)"""
    hits = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append((self.path, self.headers.get("User-Agent")))
            if self.path == "/robots.txt":
                body = (robots or "").encode()
                code = 200 if robots is not None else 404
                self.send_response(code)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return self.wfile.write(body)
            status, ctype, body, extra = (routes.get(self.path) or (404, "text/html", "not found", {}))
            raw = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1], hits


class Probe(unittest.TestCase):
    def run_probe(self, routes, robots=None, **kw):
        srv, base, hits = site(routes, robots)
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        lines = []
        res = community.probe(base, say=lines.append, sleep=lambda s: None, pause=0, **kw)
        return res, "\n".join(lines), hits

    def test_a_plain_html_board_can_be_read(self):
        res, log, hits = self.run_probe({"/": (200, "text/html", HOME, {}), "/requests": (200, "text/html", BOARD, {})}, robots="User-agent: *\nDisallow: /private/\n")
        self.assertEqual(res["verdict"], "yes")
        self.assertIn("Let us rename our guild after it is created", res["items"])
        self.assertIn("Add a search box to the backpack screen", log)
        self.assertNotIn("Home", res["items"])                                              # menu words are not requests
        self.assertIn("Feature requests", log)
        paths = [p for p, _ in hits]
        self.assertNotIn("/private/admin-ideas", paths)                                     # robots.txt obeyed
        self.assertTrue(all("PixinBot" in (ua or "") for _, ua in hits))                    # honest about who is reading
        self.assertEqual(paths[0], "/robots.txt")

    def test_data_embedded_in_a_javascript_page_is_read(self):
        home = HOME.replace("</body>", '<a href="/ideas">Ideas</a></body>')
        res, log, _ = self.run_probe({"/": (200, "text/html", home, {}), "/ideas": (200, "text/html", SPA, {})})
        self.assertEqual(res["verdict"], "yes")
        self.assertIn("Allow trading land between my own accounts", res["items"])
        self.assertIn("embedded JSON", log)
        self.assertIn("next.js", log)

    def test_an_empty_javascript_shell_is_partial_and_says_why(self):
        res, log, _ = self.run_probe({"/": (200, "text/html", EMPTY, {})})
        self.assertEqual(res["verdict"], "partial")
        self.assertIn("EMPTY SHELL", log)
        self.assertIn("JavaScript-rendered", res["why"])
        self.assertIn("no board link", res["why"])

    def test_a_cloudflare_challenge_is_reported_as_blocked(self):
        res, log, hits = self.run_probe({"/": (403, "text/html", CHALLENGE, {"Server": "cloudflare", "CF-RAY": "abc"})})
        self.assertEqual(res["verdict"], "no")
        self.assertIn("Cloudflare challenge", res["why"])
        self.assertIn("treats this server as a bot", res["why"])
        self.assertEqual(len([p for p, _ in hits if p == "/"]), 1)                          # it does not hammer a wall

    def test_a_challenge_page_with_status_200_is_still_a_challenge(self):
        res, _, _ = self.run_probe({"/": (200, "text/html", CHALLENGE, {})})
        self.assertEqual(res["verdict"], "no")

    def test_a_login_wall_and_rate_limit_are_named(self):
        self.assertIn("login wall", self.run_probe({"/": (401, "text/html", "login", {})})[0]["why"])
        self.assertIn("rate limiting", self.run_probe({"/": (429, "text/html", "slow down", {})})[0]["why"])

    def test_robots_txt_that_forbids_everything_stops_the_test(self):
        res, log, hits = self.run_probe({"/": (200, "text/html", HOME, {})}, robots="User-agent: *\nDisallow: /\n")
        self.assertEqual(res["verdict"], "no")
        self.assertIn("robots.txt", res["why"])
        self.assertEqual([p for p, _ in hits], ["/robots.txt"])                             # not even the home page

    def test_a_site_that_does_not_answer(self):
        res = community.probe("http://127.0.0.1:9", say=lambda l: None, sleep=lambda s: None, pause=0)
        self.assertEqual(res["verdict"], "no")
        self.assertIn("did not answer", res["why"])

    def test_the_request_budget_is_never_passed(self):
        links = "".join('<a href="/requests/%d">Feature request board %d</a>' % (i, i) for i in range(20))
        routes = {"/": (200, "text/html", "<html><body><p>%s</p>%s</body></html>" % ("Community. " * 80, links), {})}
        routes.update({"/requests/%d" % i: (200, "text/html", BOARD, {}) for i in range(20)})
        res, _, hits = self.run_probe(routes, max_requests=4)
        self.assertEqual(len(hits), 4)                                                      # robots.txt + home + 2 boards
        self.assertEqual(res["verdict"], "yes")

    def test_links_to_other_sites_and_files_are_not_followed(self):
        s = community.scan('<a href="https://other.example/ideas">Ideas elsewhere</a><a href="/logo.png">feedback logo</a><a href="/feedback">Feedback</a>')
        self.assertEqual([u for u, _ in community.board_links("https://c.example", s)], ["https://c.example/feedback"])

    def test_the_scan_ignores_scripts_and_styles_in_the_visible_text(self):
        s = community.scan("<html><head><style>body{color:red}</style><title>T</title></head><body><script>var secret = 1;</script><p>Hello world</p></body></html>")
        self.assertEqual(s.text, ["Hello world"])
        self.assertEqual(s.title, "T")


class Job(unittest.TestCase):
    def test_the_job_saves_only_the_verdict_and_names_the_next_step(self):
        import contextlib
        import io
        import tempfile
        import night_job
        from night import store as store_mod
        srv, base, _ = site({"/": (200, "text/html", HOME, {}), "/requests": (200, "text/html", BOARD, {})})
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        st = store_mod.Store(os.path.join(tempfile.mkdtemp(), "t.db"))

        class Eng:
            store = st
        old = community.BASE, community.PAUSE
        community.PAUSE = 0
        orig = community.probe
        community.probe = lambda **k: orig(base, **k)
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = night_job.job_community_test(Eng(), "2026-11-20")
        finally:
            community.probe = orig
            community.BASE, community.PAUSE = old
        self.assertEqual(code, 0)
        self.assertEqual(st.get("community_read"), "yes 2026-11-20")
        self.assertIn("VERDICT: YES", buf.getvalue())
        self.assertIn("round-up can be built", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
