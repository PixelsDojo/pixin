"""P3a-2a: AMA detection (YouTube channel feed, xflux fallback), the 24-hour reminder that repeats daily, and the transcript intake in Telegram (files and messages)."""
import contextlib
import datetime
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import ama, docx, intake, runner  # noqa: E402

NOW = datetime.datetime(2026, 11, 18, 8, 0, 0)          # UTC
YT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
 <entry><id>yt:video:AAA11111111</id><yt:videoId>AAA11111111</yt:videoId><title>Pixels AMA with the team - November</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=AAA11111111"/><published>2026-11-16T15:00:00+00:00</published></entry>
 <entry><id>yt:video:BBB22222222</id><yt:videoId>BBB22222222</yt:videoId><title>Farming trailer</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=BBB22222222"/><published>2026-11-17T15:00:00+00:00</published></entry>
 <entry><id>yt:video:CCC33333333</id><yt:videoId>CCC33333333</yt:videoId><title>Pixels AMA - old one</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=CCC33333333"/><published>2026-09-01T15:00:00+00:00</published></entry>
 <entry><id>yt:video:DDD44444444</id><yt:videoId>DDD44444444</yt:videoId><title>Live stream tomorrow</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=DDD44444444"/><published>2026-11-19T15:00:00+00:00</published></entry>
</feed>"""
LONG = "Luke: welcome everyone to the AMA. " + "Heidi: here is another answer about farming and land. " * 12


class DetectTests(T.Env):
    def test_only_recent_ama_or_live_videos_are_added_once(self):
        new = ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW, log=lambda m: None)
        self.assertEqual(new, ["Pixels AMA with the team - November"])                   # not the trailer, not the old one, not one in the future
        self.assertEqual(ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW, log=lambda m: None), [])
        row = self.store.amas("waiting")[0]
        self.assertEqual((row["vid"], row["published"]), ("AAA11111111", "2026-11-16 15:00:00"))

    def test_the_feed_that_cannot_be_read_falls_back_to_one_xflux_search_a_day(self):
        def boom():
            raise OSError("blocked")
        logs = []
        xf = self.xf()
        xf.search = lambda q, cursor=None: ([{"id": "9", "text": "Join our community AMA live tomorrow with the team and answer your questions", "created_at": "2026-11-16T15:00:00Z",
                                              "url": "https://twitter.com/pixels_online/status/9", "likes": 1}], None, {})
        new = ama.detect(self.store, feed_fn=boom, xf=xf, now=NOW, log=logs.append)
        self.assertEqual(len(new), 1)
        self.assertTrue(any("could not be read" in l for l in logs))
        self.assertEqual(self.store.amas()[0]["source"], "x")
        xf.search = lambda *a, **k: (_ for _ in ()).throw(AssertionError("a second search on the same day"))
        ama.detect(self.store, feed_fn=boom, xf=xf, now=NOW, log=lambda m: None)         # same day: no second call

    def test_a_ledger_topic_does_not_hide_a_new_youtube_video_id(self):
        self.store.seed()
        cov = self.store.all("SELECT topic FROM ledger WHERE topic LIKE '%AMA%'")
        self.assertTrue(cov)
        xml = YT_XML.replace("Pixels AMA with the team - November", cov[0]["topic"])
        self.assertEqual(ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(xml), now=NOW, log=lambda m: None, air_fn=lambda vid: None), [cov[0]["topic"]])
        self.assertEqual(self.store.amas()[0]["vid"], "AAA11111111")

    def test_a_new_youtube_id_is_a_new_ama_even_when_every_week_has_the_same_title(self):
        """Weekly Pixels AMAs all use the title 'Pixels Live Stream AMA'. A later video ID is a new AMA even after the first one is in the ledger."""
        title = "Pixels Live Stream AMA"
        self.store.add_ama("SsjBfg4vB3I", title, "https://www.youtube.com/watch?v=SsjBfg4vB3I", "2026-11-19 06:08:21", "youtube")
        self.store.set_ama(1, status="done")
        self.store.add_ledger("2026-11-20", "AMA", "https://www.youtube.com/watch?v=SsjBfg4vB3I", title, source="ama done (owner: already covered)")
        self.store.add_ledger("2026-11-21", "X", "", "AMA recap " + title, source="approved")
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
 <entry><id>yt:video:8Nt56Xm08gA</id><yt:videoId>8Nt56Xm08gA</yt:videoId><title>Pixels Live Stream AMA</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=8Nt56Xm08gA"/><published>2026-12-17T06:27:08+00:00</published></entry>
 <entry><id>yt:video:SsjBfg4vB3I</id><yt:videoId>SsjBfg4vB3I</yt:videoId><title>Pixels Live Stream AMA</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=SsjBfg4vB3I"/><published>2026-11-19T06:08:21+00:00</published></entry>
</feed>"""
        now = datetime.datetime(2026, 12, 20, 0, 10, 0)                                 # 20 Dec: the 17 Dec AMA is inside the 10-day lookback
        new = ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(xml), now=now, log=lambda m: None, air_fn=lambda vid: None)
        self.assertEqual(new, [title])
        vids = [r["vid"] for r in self.store.amas()]
        self.assertEqual(vids, ["SsjBfg4vB3I", "8Nt56Xm08gA"])
        self.assertEqual(self.store.amas()[1]["status"], "waiting")


class CutoffAndFileTests(T.Env):
    def test_only_streams_from_16_nov_onward_count_and_old_waiting_ones_are_closed(self):
        xml = YT_XML.replace("2026-11-16T15:00:00+00:00", "2026-11-15T10:00:00+00:00")                 # 15 Nov 12:00 SAST: before the cutoff
        self.assertEqual(ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(xml), now=NOW, log=lambda m: None), [])
        self.store.add_ama("old1", "Pixels AMA before", "", "2026-11-14 10:00:00", "youtube")
        self.store.add_ama("new1", "Pixels AMA after", "", "2026-11-16 08:00:00", "youtube")
        self.assertEqual(ama.purge_old(self.store, lambda m: None), 1)
        self.assertEqual([(r["title"], r["status"]) for r in self.store.amas()], [("Pixels AMA before", "skipped"), ("Pixels AMA after", "waiting")])

    def test_the_waiting_list_is_also_a_file_in_the_webui_workspace(self):
        ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW, log=lambda m: None)
        path = ama.write_waiting_file(self.store, os.path.join(self.tmp, "AMA waiting.md"))
        text = open(path).read()
        self.assertIn("## 1. Pixels AMA with the team - November", text)
        self.assertIn("Stream: Mon 16 Nov 2026, 17:00 SAST", text)
        self.assertIn("https://www.youtube.com/watch?v=AAA11111111", text)
        self.store.set_ama(1, status="done")
        self.assertIn("Nothing is waiting", open(ama.write_waiting_file(self.store, path)).read())

    def test_the_engine_rewrites_the_file_when_the_list_changes(self):
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        eng = self.engine()
        eng.xf = None
        ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW, log=lambda m: None)
        eng.write_ama_file()
        self.assertIn("November", open(os.environ["PIXIN_AMA_FILE"]).read())
        eng.intake.handle({"update_id": 1, "chat": nf.TG_CHAT, "text": "ama skip 1", "caption": "", "document": None, "photos": []})
        self.assertIn("Nothing is waiting", open(os.environ["PIXIN_AMA_FILE"]).read())


class InboxSyncTests(T.Env):
    def setUp(self):
        super().setUp()
        ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW, log=lambda m: None)
        self.eng = self.engine()
        self.eng.xf = None
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")

    def test_the_waiting_list_is_published_to_the_site_only_when_it_changes(self):
        self.eng.sync_inbox()
        a = self.door_state["amas"]
        self.assertEqual((a[0]["n"], a[0]["title"], a[0]["stream"]), (1, "Pixels AMA with the team - November", "Mon 16 Nov 2026, 17:00 SAST"))
        n = len([c for c in self.door_state["calls"] if c[1].endswith("/inbox/amas")])
        self.eng.sync_inbox()
        self.assertEqual(len([c for c in self.door_state["calls"] if c[1].endswith("/inbox/amas")]), n)            # unchanged: not sent again
        self.store.set_ama(1, status="skipped")
        self.eng.sync_inbox()
        self.assertEqual([(x["n"], x["status"], x["date"]) for x in self.door_state["amas"]], [(1, "skipped", "2026-11-16")])       # every AMA is listed, with its status: the site's date form can fix any of them
        self.assertEqual(a[0]["status"], "waiting")

    def test_a_transcript_pasted_on_the_site_is_stored_confirmed_on_telegram_and_then_deleted_there(self):
        self.door_state["inbox"].append({"id": 5, "ref": "1", "title": "Pixels AMA with the team - November", "text": LONG})
        self.assertEqual(self.eng.sync_inbox(), 1)
        row = self.store.amas()[0]
        self.assertEqual(row["status"], "got")
        self.assertEqual(self.store.transcript(row["transcript_id"])["text"], LONG.strip())
        sent = [m["text"] for m in self.tg["sent"]]
        self.assertTrue(any(s.startswith("Got the transcript ✅") and "Mon 16 Nov 2026" in s for s in sent), sent)
        self.assertEqual(self.door_state["acked"], [5])                                                              # deleted on the site only after it was stored
        self.assertIn("transcript received", open(os.environ["PIXIN_AMA_FILE"]).read())

    def test_a_transcript_for_an_ama_that_is_gone_is_reported_and_removed(self):
        self.door_state["inbox"].append({"id": 6, "ref": "77", "title": "Ghost AMA", "text": LONG})
        self.assertEqual(self.eng.sync_inbox(), 0)
        self.assertTrue(any("no longer know" in m["text"] for m in self.tg["sent"]))
        self.assertEqual(self.door_state["acked"], [6])

    def test_a_failing_door_is_logged_once_and_never_stops_the_clock(self):
        self.eng.door = None
        self.assertEqual(self.eng.sync_inbox(), 0)
        class Broken:
            def publish_amas(self, *a):
                raise OSError("down")
        self.eng.door = Broken()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.eng.sync_inbox_throttled(0)
            self.eng.sync_inbox_throttled(0)
        self.assertEqual(buf.getvalue().count("inbox: OSError down"), 1)


class AdminTabInboxTests(T.Env):
    """Voice examples, the creator list and answers to open questions sent from the site's Pixin tab."""
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        self.eng = self.engine()
        self.eng.xf = None

    def put(self, i, kind, text, ref=""):
        self.door_state["inbox"].append({"id": i, "kind": kind, "ref": ref, "title": kind, "text": text})

    def sent(self):
        return [m["text"] for m in self.tg["sent"]]

    def test_voice_examples_are_split_on_empty_lines_and_confirmed_in_one_line(self):
        posts = ["gm farmers %d, water your crops and farm smart today @pixels_online" % i for i in range(5)]
        self.put(1, "voice", "\n\n".join(posts))
        self.eng.sync_inbox()
        from night import voice
        self.assertEqual(len(voice.examples(self.store)), 5)
        self.assertTrue(any(s.startswith("Got your posts ✅ (5 new, 5 saved in total). Tonight I will write up your style") for s in self.sent()), self.sent())
        self.assertEqual(self.door_state["acked"], [1])

    def test_the_creator_list_is_cleaned_saved_and_published_back_to_the_page(self):
        self.put(2, "creators", "@FarmQueen\nhttps://x.com/BuilderBob/status/1\nnot a handle!!\nfarmqueen\n  pixels_fan ")
        self.eng.sync_inbox()
        from night import creators
        self.assertEqual(creators.get(self.store), ["FarmQueen", "BuilderBob", "pixels_fan"])
        self.assertTrue(any(s.startswith("Creator list saved ✅ (3 creators). I skipped these because they do not look like handles: not a handle!!") for s in self.sent()), self.sent())
        self.eng.sync_inbox()
        self.assertEqual(self.door_state["states"]["creators"], ["FarmQueen", "BuilderBob", "pixels_fan"])

    def test_open_questions_are_published_and_an_answer_from_the_page_is_noted(self):
        self.store.add_item(self.DAY, "giveaway", "question", "—", "giveaway date", "When is this month's X giveaway?")
        self.store.put("list_day", self.DAY)
        self.store.number_items(self.DAY)
        self.eng.sync_inbox()
        q = self.door_state["states"]["open_questions"]
        self.assertEqual((q[0]["n"], q[0]["topic"]), (1, "giveaway date"))
        self.put(3, "note", "12 December", ref="1")
        self.eng.sync_inbox()
        self.assertEqual(self.store.get("note_%s_1" % self.DAY), "12 December")
        self.assertTrue(any(s == "Thanks ✅ I noted your answer to number 1." for s in self.sent()), self.sent())
        self.eng.sync_inbox()
        self.assertEqual(self.door_state["states"]["open_questions"], [])                 # answered: gone from the page

    def test_an_item_that_fails_stays_in_the_inbox_and_an_unknown_kind_is_discarded(self):
        self.put(4, "note", "hello", ref="x")                                             # ref is not a number: fails, not acknowledged
        self.put(5, "weird", "x")
        self.eng.sync_inbox()
        self.assertEqual(self.door_state["acked"], [5])
        self.assertTrue(any("did not understand" in s for s in self.sent()))


class ReminderTests(T.Env):
    def test_the_reminder_comes_once_after_the_weekly_fetch_and_does_not_nag_every_day(self):
        xml = YT_XML.replace("2026-11-16T15:00:00+00:00", "2026-11-18T16:00:00+00:00")                 # Wed 18 Nov 18:00 SAST
        ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(xml), now=datetime.datetime(2026, 11, 19, 8, 0), log=lambda m: None, air_fn=lambda vid: None)
        bot = self.bot()
        self.assertEqual(ama.send_reminders(self.store, bot, "2026-11-18", now=datetime.datetime(2026, 11, 18, 20, 0)), 0)  # AMA day: no reminder yet
        self.store.put("ama_watch_week", "2026-11-18")
        self.assertEqual(ama.send_reminders(self.store, bot, "2026-11-19", now=datetime.datetime(2026, 11, 19, 11, 0)), 1)   # Thursday 13:00 SAST after the weekly fetch
        self.assertEqual(ama.send_reminders(self.store, bot, "2026-11-19", now=datetime.datetime(2026, 11, 19, 8, 0)), 0)   # once
        self.assertEqual(ama.send_reminders(self.store, bot, "2026-11-20", now=datetime.datetime(2026, 11, 20, 8, 0)), 0)   # no daily nag
        sent = [m["text"] for m in self.tg["sent_fn"]()] if "sent_fn" in self.tg else [m["text"] for m in self.tg["sent"]]
        self.assertTrue(all(t.startswith("Hi Lizzy, the AMA transcript should be out now") for t in sent) and len(sent) == 1, sent)
        self.assertIn("Pixels AMA with the team - November (aired Wed 18 Nov 2026, 18:00 SAST) https://www.youtube.com/watch?v=AAA11111111", sent[0])
        self.assertIn("AMA waiting.md", sent[0])
        self.assertNotIn("every day", sent[0])
        n = self.store.amas()[0]["n"]
        self.store.set_ama(n, status="skipped")
        self.assertEqual(ama.send_reminders(self.store, bot, "2026-11-26", now=datetime.datetime(2026, 11, 26, 8, 0)), 0)   # skipped / pasted: no more


class IntakeTests(T.Env):
    def setUp(self):
        super().setUp()
        ama.detect(self.store, feed_fn=lambda: ama.parse_youtube_feed(YT_XML), now=NOW, log=lambda m: None)
        self.t = [1000.0]
        self.bot_ = self.bot()
        self.logs = []
        self.it = intake.Intake(self.store, self.bot_, log=self.logs.append, now_fn=lambda: self.t[0])

    def msg(self, text="", document=None, caption=""):
        return {"update_id": 1, "chat": nf.TG_CHAT, "text": text, "caption": caption, "document": document, "photos": []}

    def doc(self, name, content, caption="", hex=False):
        self.tg["inject_doc"](nf.TG_CHAT, name, content, caption, hex)
        upd = self.bot_.messages(None, 1)[-1]
        return upd

    def test_a_txt_file_is_the_whole_transcript(self):
        m = self.doc("ama.txt", LONG)
        reply = self.it.handle(m)
        self.assertIn("Got the transcript", reply)
        row = self.store.amas()[0]
        self.assertEqual(row["status"], "got")
        self.assertEqual(self.store.transcript(row["transcript_id"])["text"], LONG.strip())

    def test_several_messages_are_joined_in_order_and_finish_on_done_or_after_ten_quiet_minutes(self):
        cut = LONG.rfind(" ", 0, 300)                                         # a long paste is cut by the app between words
        self.assertIn("Got piece 1", self.it.handle(self.msg("transcript: " + LONG[:cut])))
        self.assertIn("Got piece 2", self.it.handle(self.msg("transcript: " + LONG[cut:])))
        self.assertEqual(self.store.amas()[0]["status"], "waiting")
        reply = self.it.handle(self.msg("transcript done"))
        self.assertIn("Got the transcript", reply)
        self.assertEqual(" ".join(self.store.transcript(self.store.amas()[0]["transcript_id"])["text"].split()), " ".join(LONG.split()))
        # the quiet-time route
        self.store.add_ama("manual:2", "Second AMA", "", "", "manual")
        n2 = self.store.amas("waiting")[0]["n"]
        self.it.handle(self.msg("transcript %d: %s" % (n2, LONG)))
        self.assertEqual(self.it.flush_quiet(), [])
        self.t[0] += 601
        out = self.it.flush_quiet()
        self.assertEqual(len(out), 1)
        self.assertIn("Got the transcript", out[0])

    def test_with_two_ama_waiting_it_asks_which_one(self):
        self.store.add_ama("manual:2", "Second AMA", "", "", "manual")
        self.assertIn("Which one is this", self.it.handle(self.msg("transcript: " + LONG)))
        self.assertIn("1.", self.it.handle(self.msg("ama list")))
        self.assertIn("Got the transcript", self.it.handle(self.doc("x.txt", LONG, caption="transcript 2")))
        self.assertEqual(self.store.ama(2)["status"], "got")

    def test_a_word_document_is_read(self):
        import io as _io
        import zipfile
        buf = _io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            body = "".join('<w:p><w:r><w:t>%s</w:t></w:r></w:p>' % line for line in (LONG[:150], LONG[150:300], LONG[300:]))
            z.writestr("word/document.xml", '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>%s</w:body></w:document>' % body)
        self.assertIn("welcome everyone", docx.to_text(buf.getvalue()))
        reply = self.it.handle(self.doc("ama.docx", buf.getvalue().hex(), hex=True))
        self.assertIn("Got the transcript", reply)

    def test_too_short_and_skip_and_unrelated_messages(self):
        self.assertIn("too short", self.it.handle(self.msg("transcript: tiny")) and self.it.handle(self.msg("transcript done")))
        self.assertIsNone(self.it.handle(self.msg("yes 1")))                       # approval commands are not taken
        self.assertIn("I skipped AMA 1", self.it.handle(self.msg("ama skip 1")))
        self.assertEqual(self.store.amas()[0]["status"], "skipped")

    def test_ama_done_and_skip_take_several_numbers_and_done_is_logged_in_the_tracker(self):
        for i in (2, 3):
            self.store.add_ama("manual:%d" % i, "Extra AMA number %d" % i, "https://www.youtube.com/watch?v=x%d" % i, "", "manual")
        out = self.it.handle(self.msg("ama done 1 2"))
        self.assertIn("AMA 1 (", out)
        self.assertIn("marked as covered", out)
        self.assertIn("AMA 2 (", out)
        self.assertEqual([r["status"] for r in self.store.amas()], ["done", "done", "waiting"])
        self.assertTrue(self.store.covered("Extra AMA number 2"))                          # in the ledger: never suggested again
        self.assertIn("I skipped AMA 3", self.it.handle(self.msg("ama skip 3")))
        self.assertEqual(self.store.amas("waiting"), [])
        self.assertIn("already done", self.it.handle(self.msg("ama done 1")))
        self.assertIn("do not have AMA number 9", self.it.handle(self.msg("ama skip 9")))
        self.assertEqual(ama.send_reminders(self.store, self.bot_, "2026-11-20", now=NOW + datetime.timedelta(days=3)), 0)

    def test_the_engine_routes_files_and_messages_and_still_answers_approval_commands(self):
        eng = self.engine()
        eng.xf = None
        self.tg["inject"](nf.TG_CHAT, "list")
        self.tg["inject_doc"](nf.TG_CHAT, "ama.txt", LONG, "")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(eng.poll_once(timeout=1), 2)
        sent = [m["text"] for m in self.tg["sent"]]
        self.assertTrue(any("Got the transcript" in s for s in sent), sent)
        self.assertEqual(self.store.amas()[0]["status"], "got")


if __name__ == "__main__":
    unittest.main()
