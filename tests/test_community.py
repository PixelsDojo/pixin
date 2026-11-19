"""P3a-2 release 3: community_test. Can Pixin read the community.pixels.xyz request boards from this server (no API)? Tested against local fake sites: a plain HTML board,
a JavaScript-only shell with data embedded in the page, a Cloudflare challenge, a robots.txt that forbids it, an empty shell, a site that does not answer."""
import json
import os
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
from night import community  # noqa: E402

community.API_BASE = community.BASE = "http://127.0.0.1:9"                                   # these tests NEVER touch the real site or its API (every test passes its own local fake)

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


SECRET_NAMES = ("SecretAuthorOne", "SecretAuthorTwo", "wallet0xDEADBEEF")


def api_json(n=12):
    reqs = []
    for i in range(n):
        reqs.append({"id": "id-%d" % i, "title": "Request number %d: make the thing better" % i, "category": ["Gameplay", "pets", "UGC"][i % 3], "status": "open",
                     "upvoteCount": 100 - i * 7 if i != 5 else 3, "commentCount": i, "createdAt": "2026-11-%02dT10:00:00.000Z" % (1 + i), "updatedAt": "2026-11-18T10:00:00.000Z",
                     "authorUsername": SECRET_NAMES[i % 2], "authorWallet": SECRET_NAMES[2], "excerpt": "Text of request %d." % i, "bounty": None,
                     "pool": {"totalWei": "0"}, "stages": [], "viewerHasUpvoted": False})
    return json.dumps({"requests": reqs})


API = "/v1/feature-requests?view=hot&status=open"


class ApiProbe(unittest.TestCase):
    def run_api(self, routes, robots=None, **kw):
        srv, base, hits = site(routes, robots)
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        lines, sleeps = [], []
        res = community.probe_api(base, say=lines.append, sleep=sleeps.append, pause=1.5, **kw)
        return res, "\n".join(lines), hits, sleeps

    def test_the_public_endpoint_is_read_with_two_requests_and_a_pause(self):
        res, log, hits, sleeps = self.run_api({API: (200, "application/json; charset=utf-8", api_json(), {})})
        self.assertEqual(res["verdict"], "yes")
        self.assertEqual([p for p, _ in hits], ["/robots.txt", API])                          # robots.txt, then ONE data request
        self.assertEqual(sleeps, [1.5])                                                       # 1.5 s between them
        self.assertEqual((res["count"], res["requests_used"], res["data_call"], res["final"]), (12, 2, True, False))
        self.assertTrue(all("PixinBot" in (ua or "") for _, ua in hits))

    def test_the_report_has_counts_the_top_ten_by_votes_and_the_fields(self):
        _, log, _, _ = self.run_api({API: (200, "application/json", api_json(), {})})
        self.assertIn("JSON: 12 requests", log)
        for f in ("title", "upvoteCount", "commentCount", "createdAt", "excerpt", "bounty", "pool", "stages"):
            self.assertIn(f, log)
        self.assertIn("top 10 by votes:", log)
        top = [l for l in log.splitlines() if l.startswith("    ") and " votes," in l]
        self.assertEqual(len(top), 10)
        self.assertIn("1. 100 votes", top[0])                                                 # most votes first
        votes = [int(l.split(". ", 1)[1].split(" votes")[0]) for l in top]
        self.assertEqual(votes, sorted(votes, reverse=True))
        self.assertIsNone(re.search(r"(?<!\d)3 votes", "\n".join(top)))                          # request 5 has 3 votes: it is not in the top 10
        self.assertIn("status: open 12", log)
        self.assertIn("categories: Gameplay 4, pets 4, UGC 4", log)

    def test_who_wrote_a_request_is_never_shown(self):
        res, log, _, _ = self.run_api({API: (200, "application/json", api_json(), {})})
        for secret in SECRET_NAMES:
            self.assertNotIn(secret, log)
            self.assertNotIn(secret, json.dumps(res))
        self.assertNotIn("authorUsername", log)                                               # not even the field name
        self.assertNotIn("authorWallet", log)
        self.assertIn("2 field(s) about who wrote it: ignored, never read or shown", log)
        rec = community.sanitize(json.loads(api_json(1))["requests"][0])
        self.assertEqual(sorted(rec), sorted(community.KEEP))
        self.assertNotIn("authorUsername", rec)

    def test_robots_txt_that_forbids_the_api_stops_before_the_data_request(self):
        res, log, hits, _ = self.run_api({API: (200, "application/json", api_json(), {})}, robots="User-agent: *\nDisallow: /v1/\n")
        self.assertEqual((res["verdict"], res["final"], res["data_call"]), ("no", True, False))
        self.assertEqual([p for p, _ in hits], ["/robots.txt"])

    def test_a_json_robots_answer_or_the_spa_html_is_not_taken_for_rules(self):
        res, _, hits, _ = self.run_api({API: (200, "application/json", api_json(), {})}, robots='{"error": "not found"}')
        self.assertEqual(res["verdict"], "yes")
        res, _, _, _ = self.run_api({API: (200, "application/json", api_json(), {})}, robots="<!DOCTYPE html><html></html>")
        self.assertEqual(res["verdict"], "yes")

    def test_walls_and_errors_are_named(self):
        r, _, _, _ = self.run_api({API: (429, "text/plain", "slow down", {})})
        self.assertEqual((r["verdict"], r["final"]), ("no", True))
        self.assertIn("rate limiting", r["why"])
        r, _, _, _ = self.run_api({API: (403, "text/html", "no", {"Server": "cloudflare"})})
        self.assertIn("Cloudflare", r["why"])
        r, _, _, _ = self.run_api({API: (500, "text/plain", "oops", {})})
        self.assertEqual((r["verdict"], r["final"]), ("no", False))                           # a plain error: the page test may still be tried

    def test_not_json_or_a_different_shape_is_partial(self):
        r, _, _, _ = self.run_api({API: (200, "text/html", "<html>app shell</html>", {})})
        self.assertEqual(r["verdict"], "partial")
        self.assertIn("not JSON", r["why"])
        r, _, _, _ = self.run_api({API: (200, "application/json", json.dumps({"items": []}), {})})
        self.assertEqual(r["verdict"], "partial")
        self.assertIn("expected", r["why"])
        r, _, _, _ = self.run_api({API: (200, "application/json", json.dumps({"requests": [{"title": "only one request here"}]}), {})})
        self.assertEqual(r["verdict"], "partial")

    def test_a_site_that_does_not_answer(self):
        res = community.probe_api("http://127.0.0.1:9", say=lambda l: None, sleep=lambda s: None, pause=0)
        self.assertEqual(res["verdict"], "no")

    def test_the_budget_is_never_passed(self):
        res, _, hits, _ = self.run_api({API: (200, "application/json", api_json(), {})}, budget=1)
        self.assertEqual(len(hits), 1)                                                        # robots.txt only: no budget left for the data request
        self.assertEqual(res["verdict"], "no")


class NoRealNetwork(unittest.TestCase):
    def test_the_defaults_in_these_tests_point_nowhere(self):
        self.assertTrue(community.API_BASE.startswith("http://127.0.0.1") and community.BASE.startswith("http://127.0.0.1"))


class Job(unittest.TestCase):
    def test_the_job_saves_only_the_verdict_and_names_the_next_step(self):
        code, out, st, ahits, phits = self.run_job({API: (500, "text/plain", "oops", {})}, {"/": (200, "text/html", HOME, {}), "/requests": (200, "text/html", BOARD, {})})
        self.assertEqual(code, 0)
        self.assertEqual(st.get("community_read"), "yes page 2026-11-20 n=3")
        self.assertIn("VERDICT: YES (page)", out)
        self.assertIn("round-up can be built", out)

    def run_job(self, api_routes, page_routes=None, robots=None):
        import contextlib
        import io
        import tempfile
        import night_job
        from night import store as store_mod
        asrv, abase, ahits = site(api_routes, robots)
        psrv, pbase, phits = site(page_routes or {"/": (200, "text/html", EMPTY, {})})
        for sv in (asrv, psrv):
            self.addCleanup(lambda sv=sv: (sv.shutdown(), sv.server_close()))
        st = store_mod.Store(os.path.join(tempfile.mkdtemp(), "t.db"))

        class Eng:
            store = st
        saved = (community.API_BASE, community.BASE, community.PAUSE, community.probe_api, community.probe)
        oa, op = community.probe_api, community.probe
        community.PAUSE = 0
        community.probe_api = lambda **k: oa(abase, **k)
        community.probe = lambda **k: op(pbase, **k)
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = night_job.job_community_test(Eng(), "2026-11-20")
        finally:
            community.API_BASE, community.BASE, community.PAUSE, community.probe_api, community.probe = saved
        return code, buf.getvalue(), st, ahits, phits

    def test_the_job_tries_the_api_first_stores_only_the_verdict_and_skips_the_page(self):
        code, out, st, ahits, phits = self.run_job({API: (200, "application/json", api_json(), {})})
        self.assertEqual(code, 0)
        self.assertEqual(st.get("community_read"), "yes api 2026-11-20 n=12")
        self.assertEqual(st.get("community_api_last"), "2026-11-20")                          # the weekly allowance starts here
        self.assertIn("VERDICT: YES (api)", out)
        self.assertEqual(phits, [])                                                           # the page was not touched
        self.assertEqual(len(ahits), 2)
        for secret in SECRET_NAMES:
            self.assertNotIn(secret, out)
        self.assertEqual(st.all("SELECT key, value FROM meta WHERE key NOT IN ('community_read', 'community_api_last')"), [])        # nothing else saved

    def test_the_job_falls_back_to_the_page_only_when_the_api_is_not_a_wall(self):
        code, out, st, ahits, phits = self.run_job({API: (500, "text/plain", "oops", {})})
        self.assertEqual(code, 1)
        self.assertIn("trying the page itself", out)
        self.assertGreaterEqual(len(phits), 1)
        self.assertLessEqual(len(ahits) + len(phits), community.MAX_REQUESTS)               # 8 requests in all
        self.assertTrue(st.get("community_read").startswith("partial page"))

    def test_the_job_stops_when_robots_says_no_and_does_not_try_the_page(self):
        code, out, st, ahits, phits = self.run_job({API: (200, "application/json", api_json(), {})}, robots="User-agent: *\nDisallow: /\n")
        self.assertEqual(code, 1)
        self.assertEqual(phits, [])
        self.assertEqual(len(ahits), 1)
        self.assertEqual(st.get("community_api_last"), None)                                  # no data request was made
        self.assertIn("VERDICT: NO", out)


if __name__ == "__main__":
    unittest.main()
