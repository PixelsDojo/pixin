"""PIXIN_RUN_ONCE=transcript_test: the three ways of getting a YouTube transcript, against a fake YouTube (no network)."""
import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
import transcript_test as tt  # noqa: E402
import run_once  # noqa: E402

WORDS = ("gm Pixels farmers, welcome to the AMA. Today we talk about the new backpack and the new HUD. " * 6).strip()


def make_fake(mode="ok"):
    state = {"mode": mode, "calls": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="text/html"):
            raw = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _tracks(self):
            if state["mode"] == "nocaptions":
                return []
            return [{"baseUrl": "http://127.0.0.1:%d/api/timedtext?v=ETJkFMB490E&lang=en" % self.server.server_port, "languageCode": "en", "kind": "asr"},
                    {"baseUrl": "http://127.0.0.1:%d/api/timedtext?v=ETJkFMB490E&lang=fr" % self.server.server_port, "languageCode": "fr"}]

        def do_GET(self):
            state["calls"].append(("GET", self.path))
            if self.path.startswith("/oembed"):
                return self._send(200, json.dumps({"title": "Pixels AMA", "author_name": "Pixels"}), "application/json")
            if self.path.startswith("/watch"):
                if state["mode"] == "bot":
                    return self._send(200, "<html>Sign in to confirm you're not a bot</html>")
                if state["mode"] == "watch404":
                    return self._send(404, "nope")
                pr = {"playabilityStatus": {"status": "OK"}, "captions": {"playerCaptionsTracklistRenderer": {"captionTracks": self._tracks()}}}
                return self._send(200, "<html><script>var ytInitialPlayerResponse = %s;var meta = 1;</script></html>" % json.dumps(pr))
            if self.path.startswith("/api/timedtext"):
                if "lang=fr" in self.path:
                    return self._send(200, "<transcript><text>bonjour</text></transcript>")
                if "fmt=json3" in self.path:
                    return self._send(200, json.dumps({"events": [{"segs": [{"utf8": w + " "}]} for w in WORDS.split(" ")]}), "application/json")
                return self._send(200, "<transcript>" + "".join("<text start='0'>%s</text>" % w for w in WORDS.split(" ")) + "</transcript>")
            self._send(404, "not found")

        def do_POST(self):
            state["calls"].append(("POST", self.path))
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            if self.path.startswith("/youtubei/v1/player"):
                pr = {"playabilityStatus": {"status": "OK"}, "captions": {"playerCaptionsTracklistRenderer": {"captionTracks": self._tracks()}}}
                return self._send(200, json.dumps(pr), "application/json")
            self._send(404, "not found")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state, "http://127.0.0.1:%d" % srv.server_port


class TranscriptTests(unittest.TestCase):
    def setUp(self):
        self.saved = (tt.BASE, tt.OEMBED)

    def tearDown(self):
        tt.BASE, tt.OEMBED = self.saved
        if hasattr(self, "srv"):
            self.srv.shutdown()
            self.srv.server_close()

    def fake(self, mode="ok"):
        self.srv, self.state, url = make_fake(mode)
        tt.BASE, tt.OEMBED = url, url + "/oembed"
        return url

    def test_video_ids_from_links_and_bare_ids(self):
        self.assertEqual(tt.video_id("https://www.youtube.com/watch?v=ETJkFMB490E"), "ETJkFMB490E")
        self.assertEqual(tt.video_id("https://youtu.be/ETJkFMB490E?t=5"), "ETJkFMB490E")
        self.assertEqual(tt.video_id("ETJkFMB490E"), "ETJkFMB490E")
        self.assertEqual(tt.video_id(None), "ETJkFMB490E")                                   # the owner's AMA is the default
        self.assertEqual(tt.video_id("not a video"), "ETJkFMB490E")

    def test_the_watch_page_way_reads_the_english_track_and_prefers_it_to_french(self):
        self.fake()
        text, why = tt.method_b("ETJkFMB490E")
        self.assertEqual(why, "")
        self.assertTrue(text.startswith("gm Pixels farmers"))
        self.assertGreater(len(text), 200)
        self.assertFalse(any("lang=fr" in p for _, p in self.state["calls"]))

    def test_the_player_endpoint_way(self):
        self.fake()
        text, why = tt.method_c("ETJkFMB490E")
        self.assertGreater(len(text), 200, why)

    def test_a_bot_check_page_is_named_as_that(self):
        self.fake("bot")
        text, why = tt.method_b("ETJkFMB490E")
        self.assertEqual(text, "")
        self.assertIn("confirm you're not a bot", why)

    def test_a_video_without_captions_is_named_as_that(self):
        self.fake("nocaptions")
        self.assertIn("no caption tracks", tt.method_b("ETJkFMB490E")[1])
        self.assertIn("no caption tracks", tt.method_c("ETJkFMB490E")[1])

    def test_main_reports_which_way_worked_and_exits_zero(self):
        self.fake()
        os.environ["PIXIN_TRANSCRIPT_VIDEO"] = "https://www.youtube.com/watch?v=ETJkFMB490E"
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = tt.main()
        finally:
            os.environ.pop("PIXIN_TRANSCRIPT_VIDEO")
        out = buf.getvalue()
        self.assertEqual(code, 0, out)
        self.assertIn("YouTube is reachable. Video: Pixels AMA", out)
        self.assertRegex(out, r"METHOD (A|B|C) .* WORKED: \d+ characters")
        self.assertIn("TRANSCRIPT RESULT: works from this server", out)

    def test_main_says_what_failed_and_asks_about_dora_when_nothing_works(self):
        self.fake("nocaptions")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = tt.main()
        out = buf.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("method B watch page did not work: no caption tracks", out)
        self.assertIn("method C player endpoint did not work: no caption tracks", out)
        self.assertIn("NO method worked from this server. Tell me how your Dora bot gets transcripts", out)

    def test_an_unreachable_youtube_is_reported_not_a_crash(self):
        tt.BASE, tt.OEMBED = "http://127.0.0.1:1", "http://127.0.0.1:1/oembed"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = tt.main()
        self.assertEqual(code, 1)
        self.assertIn("YouTube is NOT reachable from this server", buf.getvalue())

    def test_the_job_is_wired_into_run_once_and_needs_no_extra_install(self):
        self.assertEqual(run_once.parse("transcript_test"), ("transcript_test", None))
        self.assertEqual(run_once.JOBS["transcript_test"], [[os.path.join(ROOT, "pixin", "transcript_test.py")]])
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as fh:
            d = fh.read()
        self.assertNotIn("youtube-transcript-api", d)                # the Hermes agent already ships it (v1.2.4): nothing is installed beside it

    def test_the_spec_is_in_the_repo(self):
        with open(os.path.join(ROOT, "docs", "p3-spec.md"), encoding="utf-8") as fh:
            spec = fh.read()
        self.assertIn("Pixin: running spec", spec)
        self.assertIn("https://www.xfluxapi.com/api/v1", spec)
        self.assertIn("Content calendar (confirmed by Lizzy)", spec)

    def test_it_runs_as_a_program_and_never_prints_a_secret(self):
        env = dict(os.environ, PIXIN_YOUTUBE_BASE="http://127.0.0.1:1", PIXIN_YOUTUBE_OEMBED="http://127.0.0.1:1/oembed", XFLUX_API_KEY="xflux_secret_value_123")
        r = subprocess.run([sys.executable, os.path.join(ROOT, "pixin", "transcript_test.py")], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 1)
        self.assertIn("TRANSCRIPT RESULT: NO method worked", r.stdout)
        self.assertNotIn("xflux_secret_value_123", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
