"""Method D: the YouTube address goes to Gemini (no YouTube fetch from this server), transcribed in 15-minute pieces with timestamps and speaker names."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import fake_gemini  # noqa: E402
import gemini_transcript as gt  # noqa: E402
import transcript_test as tt  # noqa: E402

VIDEO = "https://www.youtube.com/watch?v=ETJkFMB490E"


class Base(unittest.TestCase):
    def setUp(self):
        self.srv, self.st = fake_gemini.make(0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d/v1beta" % self.srv.server_address[1]
        self.tmp = tempfile.mkdtemp()
        self.ledger = os.path.join(self.tmp, "usage.json")
        self.old = dict(os.environ)
        self.saved = (gt.BASE, gt.PACE, gt.DAILY_SECONDS)
        gt.BASE, gt.PACE = self.base, 0
        os.environ["PIXIN_DATA_DIR"] = self.tmp

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        gt.BASE, gt.PACE, gt.DAILY_SECONDS = self.saved
        os.environ.clear()
        os.environ.update(self.old)

    def run_t(self, **kw):
        return gt.transcribe(VIDEO, key=fake_gemini.KEY, ledger=self.ledger, log=lambda m: None, sleep=lambda s: None, **kw)


class TranscribeTests(Base):
    def test_the_whole_video_comes_in_15_minute_pieces_with_shifted_timestamps_and_speakers(self):
        r = self.run_t()
        self.assertEqual([(c["start"], c["end"]) for c in self.st["calls"]], [(0, 900), (900, 1800), (1800, 2700)])
        self.assertTrue(all(c["res"] == "MEDIA_RESOLUTION_LOW" and c["uri"] == VIDEO for c in self.st["calls"]))   # low resolution; the address goes to Google
        self.assertEqual(r["pieces"], 3)
        self.assertIn("[00:05] Luke:", r["text"])
        self.assertIn("[15:05] ", r["text"])                    # the second piece's [00:05] is 15 minutes in
        self.assertIn("[30:05] ", r["text"])
        self.assertTrue({"Luke", "Heidi", "Guest 1"} <= set(x.split("] ")[1].split(":")[0] for x in r["text"].split("\n\n")))
        self.assertIn("ended inside piece 3", r["ended"])
        self.assertEqual(self.st["bad"], 0)

    def test_the_test_job_asks_only_for_the_first_piece(self):
        r = self.run_t(max_chunks=1)
        self.assertEqual(len(self.st["calls"]), 1)
        self.assertEqual(r["pieces"], 1)
        self.assertIn("piece limit", r["ended"])

    def test_the_key_is_sent_in_a_header_never_in_the_address(self):
        self.run_t(max_chunks=1)
        self.assertEqual(self.st["bad"], 0)                      # the fake refuses a key in the query string

    def test_a_rate_limit_waits_and_tries_again(self):
        self.st["rate_once"] = True
        waits = []
        r = gt.transcribe(VIDEO, key=fake_gemini.KEY, ledger=self.ledger, log=lambda m: None, sleep=waits.append, max_chunks=1)
        self.assertEqual(r["pieces"], 1)
        self.assertTrue(waits and waits[0] >= 3)

    def test_an_unknown_model_falls_to_the_next_one(self):
        gt.MODELS[:] = ["gemini-9-nope", "gemini-2.5-flash"]
        try:
            r = self.run_t(max_chunks=1)
        finally:
            gt.MODELS[:] = [m.strip() for m in "gemini-2.5-flash,gemini-2.5-flash-lite,gemini-2.0-flash".split(",")]
        self.assertEqual(r["model"], "gemini-2.5-flash")

    def test_the_daily_video_allowance_is_a_hard_stop_and_survives_restarts(self):
        gt.DAILY_SECONDS = 1000
        r = self.run_t()
        self.assertEqual(r["pieces"], 1)                         # 900 used; another 900 would pass 1000
        self.assertIn("daily allowance", r["ended"])
        self.assertEqual(gt.used_seconds(self.ledger), 900)
        with self.assertRaises(gt.TranscribeError) as cm:
            self.run_t()
        self.assertEqual(cm.exception.kind, "cap")
        self.assertEqual(len(self.st["calls"]), 1)

    def test_no_key_and_a_private_video_are_explained(self):
        for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            os.environ.pop(k, None)
        with self.assertRaises(gt.TranscribeError) as cm:
            gt.transcribe(VIDEO, ledger=self.ledger)
        self.assertEqual(cm.exception.kind, "no_key")
        self.st["fail_video"] = True
        with self.assertRaises(gt.TranscribeError) as cm:
            self.run_t()
        self.assertEqual(cm.exception.kind, "blocked")
        self.assertEqual(gt.used_seconds(self.ledger), 0)         # a call that gave nothing is not counted

    def test_timestamps_shift_into_hours(self):
        self.assertEqual(gt.shift("[03:12] Heidi: hi\n[1:02:03] x", 900), "[18:12] Heidi: hi\n[1:17:03] x")
        self.assertEqual(gt.shift("[59:00] a", 900), "[1:14:00] a")
        self.assertEqual(gt.last_stamp("[01:00] a\n[14:30] b"), 870)
        self.assertEqual(gt.video_url("ETJkFMB490E"), VIDEO)


class MethodDInTheTest(Base):
    def test_transcript_test_reports_method_d_when_the_others_fail(self):
        os.environ["GEMINI_API_KEY"] = fake_gemini.KEY
        tt.BASE, tt.OEMBED = "http://127.0.0.1:1", "http://127.0.0.1:1/oembed"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = tt.main()
        out = buf.getvalue()
        self.assertEqual(code, 0, out)
        self.assertIn("METHOD D Gemini (video address sent to Google) WORKED", out)
        self.assertIn("speakers named: Guest 1, Heidi, Luke", out)
        self.assertIn("TRANSCRIPT RESULT: works from this server, method D", out)
        self.assertNotIn(fake_gemini.KEY, out)
        self.assertEqual(len(self.st["calls"]), 1)               # the test asks for 15 minutes only

    def test_without_a_key_method_d_says_so(self):
        for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            os.environ.pop(k, None)
        tt.BASE, tt.OEMBED = "http://127.0.0.1:1", "http://127.0.0.1:1/oembed"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = tt.main()
        self.assertEqual(code, 1)
        self.assertIn("method D Gemini (video address sent to Google) did not work: no_key", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
