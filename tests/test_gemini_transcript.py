"""Method D: the YouTube address goes to Gemini (no YouTube fetch from this server), transcribed in 15-minute pieces with timestamps and speaker names."""
import contextlib
import io
import json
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
        gt.MODELS[:] = ["gemini-9-nope", "gemini-3.5-flash-lite"]
        try:
            r = self.run_t(max_chunks=1)
        finally:
            gt.MODELS[:] = []
        self.assertEqual(r["model"], "gemini-3.5-flash-lite")

    def write_models_json(self, names):
        os.makedirs(os.path.join(self.tmp), exist_ok=True)
        with open(os.path.join(self.tmp, "models.json"), "w") as fh:
            json.dump({"providers": [{"name": "gemini", "results": [{"model": n, "easyOk": True} for n in names] + [{"model": "gemini-x-broken", "error": "empty"}]}],
                       "selection": {"primary": {"provider": "nvidia", "model": "m"}, "fallbacks": [{"provider": "gemini", "model": names[0]}]}}, fh)

    def test_no_model_name_is_hard_coded_the_probes_confirmed_models_are_used(self):
        self.write_models_json(["gemini-3.1-flash-lite-preview", "gemini-3.5-flash-lite"])
        self.st["retired"] = ["gemini-3.8-flash"]                                        # the newest flash is tried first, and is "no longer available"
        self.st["models"][:] = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite-preview"]
        logs = []
        r = gt.transcribe(VIDEO, key=fake_gemini.KEY, ledger=self.ledger, log=logs.append, sleep=lambda s: None, max_chunks=1)
        self.assertEqual(r["model"], "gemini-3.5-flash-lite")                               # stable before preview; unlisted newest flash is skipped
        self.assertTrue(any("gemini-3.8-flash is not listed" in l for l in logs), logs)
        self.assertTrue(any("Gemini model that works: gemini-3.5-flash-lite" in l for l in logs), logs)
        self.assertTrue(any("gemini-3.5-flash-lite, gemini-3.1-flash-lite-preview" in l for l in logs), logs)
        self.assertEqual([c["model"] for c in self.st["calls"]], ["gemini-3.5-flash-lite"])

    def test_when_the_model_list_cannot_be_read_the_flash_fallback_is_used(self):
        real = gt.listed
        gt.listed = lambda *a, **k: []
        try:
            names = gt.candidate_models(fake_gemini.KEY, self.base, log=lambda m: None)
        finally:
            gt.listed = real
        self.assertEqual(names[0], "gemini-3.8-flash")
        self.assertTrue(all("flash" in n for n in names), names)
        self.assertIn("gemini-2.5-flash", names)

    def test_a_503_is_waited_out_once_then_the_next_model_is_used_and_all_busy_means_try_tomorrow(self):
        self.write_models_json(["gemini-3.5-flash-lite", "gemini-3.1-flash-lite-preview"])
        self.st["models"][:] = ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite-preview"]
        waits, logs = [], []
        self.st["busy"] = {"gemini-3.8-flash": 1}                                           # busy once: the retry after ~30 s works
        r = gt.transcribe(VIDEO, key=fake_gemini.KEY, ledger=self.ledger, log=logs.append, sleep=waits.append, max_chunks=1)
        self.assertEqual(r["model"], "gemini-3.8-flash")
        self.assertTrue(waits and 30 <= waits[0] <= 40, waits)
        self.st["busy"], self.st["calls"][:] = {"gemini-3.8-flash": -1}, []                 # busy for good: one retry, then the next model in the list
        waits.clear()
        r = gt.transcribe(VIDEO, key=fake_gemini.KEY, ledger=self.ledger, log=logs.append, sleep=waits.append, max_chunks=1)
        self.assertEqual(r["model"], "gemini-3.5-flash-lite")
        self.assertEqual([c["model"] for c in self.st["calls"]], ["gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite"])
        self.assertEqual(len(waits), 1)
        self.assertTrue(any("still busy; trying the next" in l for l in logs), logs)
        self.st["busy"] = {m: -1 for m in self.st["models"]}                                 # everything busy: a clear 'try again later', and nothing counted
        with self.assertRaises(gt.TranscribeError) as cm:
            gt.transcribe(VIDEO, key=fake_gemini.KEY, ledger=self.ledger, log=logs.append, sleep=waits.append, max_chunks=1)
        self.assertEqual(cm.exception.kind, "busy")
        self.assertIn("try again later", str(cm.exception))
        self.assertEqual(gt.used_seconds(self.ledger), 1800)                                 # only the two pieces that worked are counted, never the busy attempts

    def test_the_newest_flash_is_used_first_when_this_key_can_use_it(self):
        self.write_models_json(["gemini-3.5-flash-lite"])
        self.st["models"][:] = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
        r = self.run_t(max_chunks=1)
        self.assertEqual(r["model"], "gemini-3.8-flash")

    def test_with_no_probe_result_the_models_google_lists_are_used(self):
        self.st["models"][:] = ["gemini-3.5-flash", "gemini-3.5-flash-lite"]
        r = self.run_t(max_chunks=1)
        self.assertEqual(r["model"], "gemini-3.5-flash")                                    # flash before flash-lite; the tts model is never chosen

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
