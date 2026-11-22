"""The AMA's real air date. The YouTube feed gives the day a stream was SCHEDULED; the stream's own page knows when it started. The owner can set the date (Telegram:
ama date N YYYY-MM-DD, or the site's form); everything made with the old date is made again; AMA 1 is corrected once."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from test_ama_content import BODY  # noqa: E402
from night import ama, runner  # noqa: E402

NOW = datetime.datetime(2026, 11, 19, 8, 0, 0)                      # UTC
FEED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
 <entry><id>yt:video:AAA11111111</id><yt:videoId>AAA11111111</yt:videoId><title>Pixels AMA with the team - Nov 16</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=AAA11111111"/><published>2026-11-16T15:00:00+00:00</published></entry>
</feed>"""


class Resp:
    def __init__(self, text):
        self.text = text

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.text.encode()


def page_opener(html):
    return lambda req, timeout=0: Resp(html)


class PageDateTests(unittest.TestCase):
    def test_the_streams_own_start_time_is_read_from_its_page(self):
        html = 'x"liveBroadcastDetails":{"isLiveNow":false,"startTimestamp":"2026-11-18T16:00:12+00:00","endTimestamp":"2026-11-18T17:10:00+00:00"}x'
        self.assertEqual(ama.real_air_time("AAA11111111", opener=page_opener(html)), datetime.datetime(2026, 11, 18, 16, 0, 12))
        self.assertEqual(ama.real_air_time("AAA11111111", opener=page_opener('<meta itemprop="startDate" content="2026-11-18T18:00:00+02:00">')), datetime.datetime(2026, 11, 18, 16, 0))
        self.assertEqual(ama.real_air_time("AAA11111111", opener=page_opener('<meta itemprop="uploadDate" content="2026-11-18">')), datetime.datetime(2026, 11, 18, 12, 0))      # a date alone = noon UTC: the same day in South Africa
        self.assertEqual(ama.real_air_time("AAA11111111", opener=page_opener('{"publishDate":"2026-11-18T09:00:00-08:00"}')), datetime.datetime(2026, 11, 18, 17, 0))

    def test_no_page_no_date_and_a_refusal_are_none_not_a_crash(self):
        self.assertIsNone(ama.real_air_time("AAA11111111", opener=page_opener("<html>consent page</html>")))
        self.assertIsNone(ama.real_air_time("not-a-video-id"))

        def boom(req, timeout=0):
            raise OSError("blocked")
        self.assertIsNone(ama.real_air_time("AAA11111111", opener=boom, log=lambda m: None))

    def test_retitle_follows_the_date_only_when_the_title_names_the_old_one(self):
        self.assertEqual(ama.retitle("Pixels AMA - Nov 16 with the team", "2026-11-16", "2026-11-18"), "Pixels AMA - Nov 18 with the team")
        self.assertEqual(ama.retitle("AMA 16th November 2026", "2026-11-16", "2026-11-18"), "AMA 18th November 2026")
        self.assertEqual(ama.retitle("AMA on 16 Nov", "2026-11-16", "2026-11-18"), "AMA on 18 Nov")
        self.assertEqual(ama.retitle("Pixels AMA with the team - November", "2026-11-16", "2026-11-18"), "Pixels AMA with the team - November")      # no day in it: unchanged
        self.assertEqual(ama.retitle("Chapter Nov 160 and Dec 16", "2026-11-16", "2026-11-18"), "Chapter Nov 160 and Dec 16")

    def test_date_rules(self):
        now = datetime.datetime(2026, 11, 19, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual(ama.date_problem("2026-11-18", now), "")
        self.assertEqual(ama.date_problem("2026-11-20", now), "")                                  # tomorrow (South Africa runs ahead of the clock the stream was in)
        self.assertIn("future", ama.date_problem("2026-11-25", now))
        self.assertIn("not a real day", ama.date_problem("2026-02-30", now))
        self.assertIn("more than a year", ama.date_problem("2025-01-01", now))


class Detect(T.Env):
    def test_the_page_date_beats_the_feed_date(self):
        logs = []
        new = ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(FEED_XML), now=NOW, log=logs.append, air_fn=lambda vid: datetime.datetime(2026, 11, 18, 16, 0, 0))
        self.assertEqual(new, ["Pixels AMA with the team - Nov 16"])
        row = self.store.ama(1)
        self.assertEqual((row["published"], row["date_source"]), ("2026-11-18 16:00:00", "page"))
        self.assertEqual(ama.when_text(row), "Wed 18 Nov 2026, 18:00 SAST")
        self.assertTrue(any("the feed says" in l and "the stream's own page says" in l for l in logs))
        self.assertEqual(ama.date_hint(row), "")                                                      # a verified date needs no warning

    def test_without_a_page_date_the_feed_date_is_used_and_the_reminder_says_it_may_be_wrong(self):
        ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(FEED_XML), now=NOW, log=lambda m: None, air_fn=lambda vid: None)
        row = self.store.ama(1)
        self.assertEqual((row["published"], row["date_source"]), ("2026-11-16 15:00:00", "feed"))
        text = ama.reminder_text([row])
        self.assertIn("I am not sure of this date. It comes from YouTube and may be the day it was scheduled", text)
        self.assertIn("ama date 1 2026-11-18", text)
        self.assertIn("ama date 1 2026-11-18", open(ama.write_waiting_file(self.store, os.path.join(self.tmp, "w.md"))).read())

    def test_the_default_never_reaches_the_real_youtube_in_tests(self):
        self.assertTrue(os.environ["PIXIN_YOUTUBE_BASE"].startswith("http://127.0.0.1"))
        ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(FEED_XML), now=NOW, log=lambda m: None)          # no air_fn: the real function, against a refused connection
        self.assertEqual(self.store.ama(1)["date_source"], "feed")


class Engine(T.Env):
    DAY = "2026-11-19"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 9, 0).isoformat()
        self.store.add_ama("AAA11111111", "Pixels AMA with the team - Nov 16", "https://www.youtube.com/watch?v=AAA11111111", "2026-11-16 15:00:00", "youtube", date_source="feed")
        self.eng = self.engine()
        self.eng.prepare(self.DAY)

    def sent(self):
        return [m["text"] for m in self.tg["sent"]]

    def test_the_telegram_command_sets_the_date_and_says_what_changed(self):
        self.tg["inject"](nf.TG_CHAT, "ama date 1 2026-11-18")
        self.eng.poll_once(timeout=0)
        row = self.store.ama(1)
        self.assertEqual((row["date_source"], ama.when_text(row, False), row["title"]), ("owner", "Wed 18 Nov 2026", "Pixels AMA with the team - Nov 18"))
        reply = [s for s in self.sent() if s.startswith("AMA 1 now has the date")][0]
        self.assertIn("AMA 1 now has the date Wed 18 Nov 2026 (it was Mon 16 Nov 2026", reply)
        self.assertIn("Its title had the old date", reply)
        self.assertIn("no transcript yet", reply.lower())
        self.assertEqual(ama.date_hint(row), "")
        self.assertIn("Stream: Wed 18 Nov 2026", open(ama.waiting_file()).read())                  # the WebUI file shows it too, without an invented time

    def test_bad_commands_are_explained_and_change_nothing(self):
        for text, want in (("ama date 1 18 Nov", "Type it like this"), ("ama date x", "Type it like this"), ("ama date 9 2026-11-18", "do not have AMA number 9"), ("ama date 1 2026-02-30", "not a real day"),
                           ("ama date 1 2026-12-30", "future"), ("ama date 1 2024-01-01", "more than a year")):
            self.tg["inject"](nf.TG_CHAT, text)
            self.eng.poll_once(timeout=0)
            self.assertIn(want, self.sent()[-1], text)
        self.assertEqual(self.store.ama(1)["date_source"], "feed")

    def test_the_reminder_is_due_24_hours_after_the_owners_date(self):
        self.eng.ama_set_date(1, "2026-11-18")
        row = self.store.ama(1)
        self.assertFalse(ama.due(row, datetime.datetime(2026, 11, 18, 21, 0)))                    # the evening of the day it aired
        self.assertTrue(ama.due(row, datetime.datetime(2026, 11, 18, 22, 0)))                     # 00:00 SAST on the 19th: the morning reminder at 09:00 sends it

    def make_recap(self, day):
        tid = self.store.add_transcript(1, BODY, 1, "test")
        os.environ["PIXIN_NIGHT_NOW"] = T.at(day, 2, 30).isoformat()
        self.eng.prepare(day)
        self.eng.step_ama_content(day)
        return tid

    def test_a_pending_recap_is_made_again_with_the_new_date(self):
        tid = self.make_recap("2026-11-18")
        first = [i for i in self.store.items_for("2026-11-18") if i["slot"] == "ama_recap_1"][0]
        self.assertIn("Mon 16 Nov 2026", first["payload"]["facts"])
        reply = self.eng.ama_set_date(1, "2026-11-18")
        self.assertIn("again with the new date tonight", reply)
        self.assertEqual([i for i in self.store.items_for("2026-11-18") if i["slot"] == "ama_recap_1"], [])      # the pending one is gone
        self.assertEqual(self.store.transcript(tid)["used"], 0)
        self.make_recap_again("2026-11-19")
        new = [i for i in self.store.items_for("2026-11-19") if i["slot"] == "ama_recap_1"][0]
        self.assertIn("Wed 18 Nov 2026", new["payload"]["facts"])
        self.assertNotIn("Mon 16 Nov 2026", new["payload"]["facts"])
        self.assertIn("Pixels AMA with the team - Nov 18", new["topic"])                             # the title carries the new date too

    def make_recap_again(self, day):
        os.environ["PIXIN_NIGHT_NOW"] = T.at(day, 2, 30).isoformat()
        self.eng.prepare(day)
        self.eng.step_ama_content(day)

    def test_an_approved_recap_stays_and_a_new_one_is_made_beside_it(self):
        self.make_recap("2026-11-18")
        item = [i for i in self.store.items_for("2026-11-18") if i["slot"] == "ama_recap_1"][0]
        self.store.set_status(item["id"], "approved")
        reply = self.eng.ama_set_date(1, "2026-11-18")
        self.assertIn("already approved the old recap", reply)
        self.assertIn("delete its wiki draft in the admin page", reply)
        old = self.store.item(item["id"])
        self.assertEqual((old["status"], old["slot"]), ("approved", "ama_recap_1_olddate%d" % item["id"]))      # kept, out of the way
        self.make_recap_again("2026-11-19")
        new = [i for i in self.store.items_for("2026-11-19") if i["slot"] == "ama_recap_1"]
        self.assertEqual(len(new), 1)
        self.assertEqual(new[0]["status"], "pending")

    def test_a_rejected_recap_is_left_alone(self):
        self.make_recap("2026-11-18")
        item = [i for i in self.store.items_for("2026-11-18") if i["slot"] == "ama_recap_1"][0]
        self.store.set_status(item["id"], "rejected")
        reply = self.eng.ama_set_date(1, "2026-11-18")
        self.assertNotIn("made again", reply)
        self.assertEqual(self.store.item(item["id"])["status"], "rejected")

    def test_the_site_form_reaches_pixin_as_an_inbox_item_and_the_list_is_published_with_the_new_date(self):
        self.door_state["inbox"].append({"id": 5, "kind": "ama_date", "ref": "1", "title": "Pixels AMA with the team - Nov 16", "text": "2026-11-18"})
        self.assertEqual(self.eng.sync_inbox(), 1)
        self.assertEqual(self.store.ama(1)["date_source"], "owner")
        self.assertTrue(any("AMA 1 now has the date Wed 18 Nov 2026" in s for s in self.sent()), self.sent())
        self.assertEqual(self.door_state["acked"], [5])
        self.eng.sync_inbox()
        listed = self.door_state["amas"][0]
        self.assertEqual((listed["date"], listed["stream"], listed["status"]), ("2026-11-18", "Wed 18 Nov 2026", "waiting"))

    def test_a_bad_or_unknown_date_from_the_site_is_refused_with_a_reason(self):
        self.door_state["inbox"].append({"id": 6, "kind": "ama_date", "ref": "1", "title": "x", "text": "2031-01-01"})
        self.door_state["inbox"].append({"id": 7, "kind": "ama_date", "ref": "99", "title": "x", "text": "2026-11-18"})
        self.eng.sync_inbox()
        self.assertEqual(self.store.ama(1)["date_source"], "feed")
        self.assertTrue(any("did not use the air date" in s and "future" in s for s in self.sent()))
        self.assertTrue(any("did not use the air date" in s and "do not have AMA number 99" in s for s in self.sent()))

    def test_ama_1_is_corrected_once_and_only_if_it_has_the_scheduled_date(self):
        self.eng.data_fixes()
        row = self.store.ama(1)
        self.assertEqual((ama.when_text(row, False), row["date_source"]), ("Wed 18 Nov 2026", "owner"))
        self.assertTrue(any(s.startswith("🔔 AMA 1 had the wrong date") for s in self.sent()))
        self.assertEqual(self.store.get("fix_ama1_date_v1"), "yes")
        n = len(self.sent())
        self.store.set_ama(1, published="2026-11-16 15:00:00", date_source="feed")                   # even if it were wrong again, the one-time fix does not run twice
        self.eng.data_fixes()
        self.assertEqual(len(self.sent()), n)
        self.assertEqual(self.store.ama(1)["date_source"], "feed")

    def test_the_fix_leaves_a_date_that_is_already_right_or_set_by_her(self):
        self.store.set_ama(1, published="2026-11-18 16:00:00", date_source="page")
        self.eng.data_fixes()
        self.assertEqual(self.store.ama(1)["published"], "2026-11-18 16:00:00")
        self.assertEqual(self.store.get("fix_ama1_date_v1"), "yes")
        self.assertEqual([s for s in self.sent() if "corrected" in s], [])

    def test_the_fix_runs_from_the_clock_and_a_fresh_install_without_ama_1_just_sets_the_flag(self):
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 12, 0).isoformat()
        self.eng.tick()
        self.assertEqual(ama.when_text(self.store.ama(1), False), "Wed 18 Nov 2026")
        self.store.exec("DELETE FROM amas")
        self.store.put("fix_ama1_date_v1", "")
        self.eng.data_fixes()
        self.assertEqual(self.store.get("fix_ama1_date_v1"), "yes")


if __name__ == "__main__":
    unittest.main()
