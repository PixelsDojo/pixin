"""Automatic AMA transcription: waiting YouTube AMAs are fetched through Gemini, saved on the same intake path, and fall back to the paste reminder."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import gemini_transcript as gt  # noqa: E402
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import ama, intake, runjobs  # noqa: E402
import night_job  # noqa: E402
import run_once  # noqa: E402

NOW = datetime.datetime(2026, 11, 19, 8, 0, 0)          # Thursday morning after the Wednesday AMA
DAY = "2026-11-19"
YT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
 <entry><id>yt:video:EEE55555555</id><yt:videoId>EEE55555555</yt:videoId><title>Pixels AMA December live</title>
  <link rel="alternate" href="https://youtu.be/EEE55555555"/><published>2026-11-18T16:00:00+00:00</published></entry>
 <entry><id>yt:video:AAA11111111</id><yt:videoId>AAA11111111</yt:videoId><title>Pixels AMA with the team - November</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=AAA11111111"/><published>2026-11-17T16:00:00+00:00</published></entry>
</feed>"""
LONG = "Luke: welcome everyone to the AMA. " + "Heidi: here is another answer about farming and land. " * 12


class AutoTranscriptTests(T.Env):
    def setUp(self):
        super().setUp()
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW, log=lambda m: None, air_fn=lambda vid: None)
        self.bot_ = self.bot()
        self.it = intake.Intake(self.store, self.bot_, log=lambda m: None, now_fn=lambda: NOW.timestamp(),
                                day_fn=lambda: DAY, on_change=lambda: None)
        self.logs = []

    def waiting(self):
        return self.store.amas("waiting")

    def test_auto_transcribing_a_waiting_youtube_ama_saves_the_transcript_marks_got_and_stops_the_reminder(self):
        row = [r for r in self.waiting() if r["vid"] == "AAA11111111"][0]
        calls = []

        def fake(url, log=print, **kw):
            calls.append(url)
            return {"text": LONG, "pieces": 1, "tokens": 10, "seconds": 900, "model": "gemini-3.8-flash", "ended": "done"}

        saved = ama.auto_transcribe(self.store, self.it, DAY, log=self.logs.append, transcribe_fn=fake)
        self.assertEqual(saved, 1)
        self.assertEqual(calls, ["https://www.youtube.com/watch?v=EEE55555555"])          # only this week's latest AMA, not last week's backlog
        got = [r for r in self.store.amas() if r["vid"] == "EEE55555555"][0]
        self.assertEqual(got["status"], "got")
        self.assertEqual(self.store.ama(row["n"])["status"], "waiting")
        self.assertEqual(self.store.transcript(got["transcript_id"])["text"], LONG.strip())
        self.assertEqual(self.store.transcript(got["transcript_id"])["via"], "gemini")
        self.store.put("ama_watch_week", "2026-11-18")
        self.assertEqual(ama.send_reminders(self.store, self.bot_, DAY, now=NOW), 0)
        self.assertTrue(any("automatic transcript saved" in l for l in self.logs), self.logs)

    def test_gemini_errors_leave_the_ama_waiting_and_the_reminder_still_works(self):
        def boom(kind):
            def fake(url, log=print, **kw):
                raise gt.TranscribeError(kind, "Gemini said no")
            return fake

        for kind in ("busy", "cap", "no_key"):
            for row in self.store.amas():
                self.store.put("ama_auto_%s_%d" % (DAY, row["n"]), "")
            saved = ama.auto_transcribe(self.store, self.it, DAY, log=self.logs.append, transcribe_fn=boom(kind))
            self.assertEqual(saved, 0)
            self.assertTrue(all(r["status"] == "waiting" for r in self.store.amas()))
        self.store.put("ama_watch_week", "2026-11-18")
        n = ama.send_reminders(self.store, self.bot_, DAY, now=NOW)
        self.assertGreaterEqual(n, 1)
        sent = [m["text"] for m in self.tg["sent"]]
        self.assertTrue(any(t.startswith("Hi Lizzy, the AMA transcript should be out now") for t in sent), sent)

    def test_only_one_automatic_attempt_per_ama_per_night(self):
        calls = []

        def fake(url, log=print, **kw):
            calls.append(url)
            raise gt.TranscribeError("busy", "later")

        ama.auto_transcribe(self.store, self.it, DAY, log=lambda m: None, transcribe_fn=fake)
        first = len(calls)
        ama.auto_transcribe(self.store, self.it, DAY, log=lambda m: None, transcribe_fn=fake)
        self.assertEqual(len(calls), first)
        self.assertTrue(all(r["status"] == "waiting" for r in self.store.amas()))

    def test_ama_fetch_detects_the_latest_ama_transcribes_it_and_reports_cleanly(self):
        self.store.exec("DELETE FROM amas")
        calls = []

        def fake(url, log=print, **kw):
            calls.append(url)
            return {"text": LONG}

        result = ama.fetch_latest(self.store, self.it, DAY, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW,
                                  log=self.logs.append, transcribe_fn=fake, air_fn=lambda vid: None)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["saved"])
        self.assertEqual(result["row"]["title"], "Pixels AMA December live")
        self.assertEqual(result["row"]["status"], "got")
        self.assertEqual(calls, ["https://www.youtube.com/watch?v=EEE55555555"])
        self.assertIn("Got the transcript", result["message"])
        self.assertEqual(self.store.transcript(result["row"]["transcript_id"])["via"], "gemini")

    def test_ama_fetch_reports_when_gemini_fails(self):
        def fake(url, log=print, **kw):
            raise gt.TranscribeError("busy", "try later")

        result = ama.fetch_latest(self.store, self.it, DAY, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW,
                                  log=lambda m: None, transcribe_fn=fake, air_fn=lambda vid: None)
        self.assertFalse(result["ok"])
        self.assertIn("could not fetch", result["message"])
        self.assertIn("paste", result["message"])
        self.assertEqual(ama.latest_ama(self.store)["status"], "waiting")

    def test_telegram_ama_fetch_and_run_ama_fetch_are_wired(self):
        seen = []
        self.it.on_ama_fetch = lambda: seen.append("fetch") or "fetching"
        self.assertEqual(self.it.handle({"update_id": 1, "chat": nf.TG_CHAT, "text": "ama fetch", "caption": "", "document": None, "photos": []}), "fetching")
        self.assertEqual(seen, ["fetch"])
        self.assertEqual(self.it.handle({"update_id": 2, "chat": nf.TG_CHAT, "text": "ama list", "caption": "", "document": None, "photos": []}).split("\n")[0], "Your AMAs:")
        self.assertIn("I skipped AMA", self.it.handle({"update_id": 3, "chat": nf.TG_CHAT, "text": "ama skip 1", "caption": "", "document": None, "photos": []}))
        self.assertEqual(runjobs.lookup("ama_fetch")[1], "ama_fetch")
        self.assertEqual(runjobs.lookup("ama fetch")[1], "ama_fetch")
        self.assertEqual(runjobs.lookup("ama")[1], "ama_content")
        self.assertEqual(run_once.parse("ama_fetch"), ("ama_fetch", None))
        self.assertIn("ama_fetch", night_job.JOBS)
        self.assertEqual(run_once.JOBS["ama_fetch"], [[os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin", "night_job.py"), "ama_fetch"]])

    def test_the_engine_night_watch_uses_auto_transcribe_and_does_not_crash(self):
        eng = self.engine()
        eng.xf = None
        os.environ["GEMINI_API_KEY"] = ""
        real = ama.auto_transcribe
        ama.auto_transcribe = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            eng.step_ama_watch(DAY)
        finally:
            ama.auto_transcribe = real
        self.assertTrue(self.store.amas("waiting"))
        self.assertEqual(self.store.get("ama_watch_week"), "2026-11-18")

    def test_scheduled_watch_skips_days_that_are_not_the_weekly_slot(self):
        self.assertEqual(ama.ama_weekday(), 2)
        self.assertEqual(ama.watch_weekday(), 3)
        self.assertTrue(ama.is_watch_day("2026-11-19"))
        self.assertFalse(ama.is_watch_day("2026-11-18"))
        self.assertTrue(ama.should_run_weekly_watch(self.store, "2026-11-19"))
        eng = self.engine()
        eng.xf = None
        called = []
        real = ama.detect
        ama.detect = lambda *a, **k: called.append("detect") or []
        try:
            eng.step_ama_watch("2026-11-18")                                         # Wednesday: the AMA day itself
        finally:
            ama.detect = real
        self.assertEqual(called, [])
        self.assertFalse(self.store.get("ama_watch_week"))

    def test_manual_ama_fetch_still_works_on_a_non_watch_day(self):
        self.store.exec("DELETE FROM amas")
        result = ama.fetch_latest(self.store, self.it, "2026-11-18", feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW,
                                  log=lambda m: None, transcribe_fn=lambda url, log=print, **kw: {"text": LONG}, air_fn=lambda vid: None)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["row"]["status"], "got")


if __name__ == "__main__":
    unittest.main()
