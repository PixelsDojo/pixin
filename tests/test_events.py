"""P3a-2 release 1: events. Announced in the Pixels Post or on @pixels_online -> ONE alert (date and time read by code, the rest asked), the owner's replies
(event time / date / skip / list) and the day-of reminder at the start time (SAST). Nothing here asks a model."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import calendar, events, runner  # noqa: E402

TODAY = datetime.date(2026, 11, 19)


def sast(day, h, m=0):
    y, mo, d = (int(x) for x in day.split("-"))
    return datetime.datetime(y, mo, d, h, m, tzinfo=calendar.SAST)


class ParseTests(unittest.TestCase):
    def test_date_and_a_utc_time_become_sast(self):
        p = events.parse("Halloween event starts Nov 25 at 14:00 UTC with prizes", TODAY)
        self.assertEqual((p["day"], p["hm"], p["past"]), ("2026-11-25", "16:00", False))
        self.assertEqual(len(p["read"]), 2)

    def test_other_ways_to_write_it(self):
        self.assertEqual(events.parse("on 25th of November, 3pm UTC", TODAY)["hm"], "17:00")
        self.assertEqual(events.parse("November 25th, 2026 at 12:30 GMT", TODAY)["day"], "2026-11-25")
        p = events.parse("Starts 25 Nov, 17:00 SAST", TODAY)
        self.assertEqual((p["day"], p["hm"]), ("2026-11-25", "17:00"))                     # already SAST: no shift
        self.assertEqual(events.parse("Dec 1 at 12 pm UTC", TODAY)["hm"], "14:00")           # 12 pm is noon

    def test_a_time_after_22_utc_moves_to_the_next_sast_day(self):
        p = events.parse("Nov 25, 23:30 UTC", TODAY)
        self.assertEqual((p["day"], p["hm"]), ("2026-11-26", "01:30"))

    def test_a_time_without_a_stated_zone_is_never_guessed(self):
        p = events.parse("Event on Nov 25 at 14:00", TODAY)
        self.assertEqual((p["day"], p["hm"]), ("2026-11-25", ""))
        p = events.parse("Event on Nov 25 at 14:00 EST", TODAY)
        self.assertEqual((p["day"], p["hm"]), ("2026-11-25", ""))                          # no daylight-saving guessing: Pixin asks

    def test_no_date_means_no_date(self):
        p = events.parse("The Farming Festival event starts on Friday", TODAY)
        self.assertEqual((p["day"], p["hm"], p["past"]), ("", "", False))
        self.assertEqual(events.parse("Friday at 14:00 UTC", TODAY)["hm"], "16:00")        # a time can be known without a date

    def test_past_dates_are_ignored_but_a_range_uses_the_first_future_date(self):
        self.assertTrue(events.parse("The event ended on Nov 10", TODAY)["past"])
        self.assertTrue(events.parse("Event on Nov 10, 2025", TODAY)["past"])
        self.assertFalse(events.parse("Event on Nov 18", TODAY)["past"])                   # yesterday still counts (a late-night stream)
        self.assertEqual(events.parse("Back on Nov 10, now running Nov 25 - Dec 2", TODAY)["day"], "2026-11-25")

    def test_nonsense_dates_and_times_are_skipped(self):
        self.assertEqual(events.parse("Nov 31 at 25:00 UTC", TODAY), {"day": "", "hm": "", "past": False, "read": []})
        self.assertIsNone(events.parse_hm("24:00"))
        self.assertEqual(events.parse_hm("7.05"), "07:05")
        self.assertIsNone(events.valid_day("2026-02-30"))


class Flow(T.Env):
    DAY = "2026-11-19"

    def feed_items(self, items):
        self.feedsrv["srv"].shutdown()
        self.feedsrv["srv"].server_close()
        self.feedsrv = nf.fake_feed(items=items)

    def now(self, day, h, m=0):
        os.environ["PIXIN_NIGHT_NOW"] = sast(day, h, m).isoformat()

    def sent(self):
        return [m["text"] for m in self.tg["sent"]]

    def test_an_announcement_is_one_alert_with_what_was_read_and_what_is_missing(self):
        import email.utils
        import time
        now_s = email.utils.formatdate(time.time() - 3600, usegmt=True)
        self.feed_items([("Halloween event starts Nov 25", "https://pixelspost.substack.com/p/halloween", now_s, "<p>The Halloween event begins on Nov 25 at 14:00 UTC.</p>"),
                         ("Farming Festival event soon", "https://pixelspost.substack.com/p/festival", now_s, "<p>The Farming Festival event is coming.</p>"),
                         ("Pixels AMA this week", "https://pixelspost.substack.com/p/ama", now_s, "<p>An AMA event with the team.</p>"),
                         ("Old tournament event", "https://pixelspost.substack.com/p/old", now_s, "<p>The tournament event ended on Nov 3.</p>")])
        eng = self.engine()
        self.now(self.DAY, 1, 0)
        eng.prepare(self.DAY)
        eng.step_news(self.DAY)
        alerts = [t for t in self.sent() if t.startswith("🔔")]
        self.assertEqual(len(alerts), 1)                                                   # ONE message for all of them
        a = alerts[0]
        self.assertIn("Halloween", a)
        self.assertIn("Wed 25 Nov, 16:00 SAST", a)
        self.assertIn("Farming Festival", a)
        self.assertIn("no clear date", a)
        self.assertNotIn("AMA", a)                                                         # AMAs have their own flow
        self.assertNotIn("Old tournament", a)                                              # past
        self.assertEqual(len(self.store.events()), 2)
        eng.step_news(self.DAY)                                                            # the same night again: nothing new, nothing re-sent
        self.assertEqual(len([t for t in self.sent() if t.startswith("🔔")]), 1)

    def test_a_failed_alert_is_sent_again_and_never_twice(self):
        self.store.add_event("k1", "Halloween event", "https://x/y", "2026-11-25", "16:00", "'Nov 25'")
        events.send_alerts(self.store, None)
        self.assertEqual(self.store.events()[0]["alerted"], 0)                             # no bot: still waiting
        self.assertEqual(events.send_alerts(self.store, self.bot()), 1)
        self.assertEqual(events.send_alerts(self.store, self.bot()), 0)
        self.assertEqual(len(self.sent()), 1)

    def test_x_posts_are_alerted_too_without_new_xflux_calls(self):
        eng = self.engine()
        self.now(self.DAY, 1, 20)
        eng.prepare(self.DAY)
        eng.feed.append({"key": "x:777", "title": "Tournament starts Nov 28", "link": "https://twitter.com/pixels_online/status/777", "published": "",
                         "text": "The big tournament event starts Nov 28 at 15:00 UTC. Sign up now.", "is_event": True, "is_ama": False})
        before = self.xf().used_today()
        eng.step_events(self.DAY)
        self.assertEqual(self.xf().used_today(), before)
        self.assertTrue(any("Sat 28 Nov, 17:00 SAST" in t for t in self.sent()))

    def test_the_owner_sets_the_time_and_the_reminder_comes_once_at_the_start(self):
        eng = self.engine()
        n = self.store.add_event("k2", "Farming Festival", "https://x/f", "2026-11-21", "", "'Nov 21'")
        self.now(self.DAY, 9, 0)
        self.tg["inject"](nf.TG_CHAT, "event time %d 17:00" % n)
        eng.poll_once(timeout=0)
        self.assertTrue(any("Reminder set" in t and "Sat 21 Nov, 17:00 SAST" in t for t in self.sent()))
        self.assertEqual(self.store.event(n)["hm"], "17:00")
        self.now("2026-11-21", 16, 59)
        eng.events_tick()
        self.assertFalse(any(t.startswith("⏰") for t in self.sent()))                     # not yet
        self.now("2026-11-21", 17, 0)
        eng.events_tick()
        eng.events_tick()
        reminders = [t for t in self.sent() if t.startswith("⏰")]
        self.assertEqual(len(reminders), 1)                                                # once, however often the clock ticks
        self.assertIn("Starting now: Farming Festival https://x/f", reminders[0])

    def test_a_reminder_missed_by_a_restart_is_late_but_sent_and_after_an_hour_it_is_dropped(self):
        eng = self.engine()
        a = self.store.add_event("a", "Event A", "", "2026-11-21", "17:00")
        b = self.store.add_event("b", "Event B", "", "2026-11-21", "09:00")
        self.store.set_event(a, alerted=1)
        self.store.set_event(b, alerted=1)
        self.now("2026-11-21", 17, 30)
        eng.events_tick()
        txt = " ".join(self.sent())
        self.assertIn("Started 30 minutes ago: Event A", txt)
        self.assertNotIn("Event B", txt)
        self.assertEqual((self.store.event(a)["reminded"], self.store.event(b)["reminded"]), (1, 2))

    def test_no_time_means_no_reminder_and_a_skipped_event_never_reminds(self):
        eng = self.engine()
        c = self.store.add_event("c", "No time", "", "2026-11-21", "")
        d = self.store.add_event("d", "Skipped", "", "2026-11-21", "17:00")
        self.store.set_event(c, alerted=1)
        self.store.set_event(d, status="skipped")
        self.now("2026-11-21", 18, 0)
        eng.events_tick()
        self.assertEqual([t for t in self.sent() if t.startswith("⏰")], [])

    def test_replies(self):
        n = self.store.add_event("e", "Farming Festival", "", "", "")
        now = sast(self.DAY, 9, 0)
        H = lambda t: events.handle(self.store, t, TODAY, now)  # noqa: E731
        self.assertIn("still need the date", H("event time %d 17:00" % n))
        self.assertIn("Sat 21 Nov, 17:00 SAST", H("event date %d 2026-11-21" % n))
        self.assertIn("Reminder set", H("event time %d 2026-11-22 18:30" % n))
        self.assertEqual((self.store.event(n)["day"], self.store.event(n)["hm"]), ("2026-11-22", "18:30"))
        self.assertIn("event time %d 17:00" % n, H("event time %d soon" % n))
        self.assertIn("event date %d 2026-11-21" % n, H("event date %d tomorrow" % n))
        self.assertIn("do not have event number 99", H("event time 99 17:00"))
        self.assertIn("already passed", H("event time %d 2026-11-18 08:00" % n))
        self.assertEqual(self.store.event(n)["reminded"], 2)
        self.assertIn("Farming Festival", H("event list"))
        self.assertIn("Farming Festival", H("events"))
        self.assertIn("skipped", H("event skip %d" % n))
        self.assertIn("No events coming up", H("event list"))
        self.assertIsNone(H("events are fun"))                                             # not a command: other handlers get it

    def test_the_week_ahead_post_gets_the_events_with_a_date(self):
        self.store.add_event("w1", "Halloween event", "", "2026-11-22", "16:00")
        self.store.add_event("w2", "Far away event", "", "2027-01-05", "16:00")
        self.store.add_event("w3", "Undated event", "", "", "")
        eng = self.engine()
        eng.prepare("2026-11-22")
        spec = eng.facts.week_ahead()
        self.assertTrue(spec["ok"])
        self.assertIn("Event: Halloween event, Sun 22 Nov, 16:00 SAST", spec["facts"])
        self.assertNotIn("Far away", spec["facts"])
        self.assertNotIn("Undated", spec["facts"])

    def test_the_feed_is_read_again_on_a_new_day(self):
        import email.utils
        import time
        eng = self.engine()
        eng.prepare("2026-11-19")
        first = len(eng.feed)
        now_s = email.utils.formatdate(time.time() - 60, usegmt=True)
        self.feed_items([("Fresh event tomorrow", "https://pixelspost.substack.com/p/fresh", now_s, "<p>An event on Nov 27 at 14:00 UTC.</p>")])
        eng.feed_fn = self.feed()
        eng.prepare("2026-11-19")
        self.assertEqual(len(eng.feed), first)                                             # same day: not read again (the steps add to it)
        eng.prepare("2026-11-20")
        self.assertEqual([i["title"] for i in eng.feed], ["Fresh event tomorrow"])         # the next night sees the new post without a restart

    def test_a_feed_that_fails_on_a_new_day_keeps_the_old_one(self):
        eng = self.engine()
        eng.prepare("2026-11-19")
        old = len(eng.feed)
        eng.feed_fn = lambda: (_ for _ in ()).throw(OSError("down"))
        eng.prepare("2026-11-20")
        self.assertEqual(len(eng.feed), old)


if __name__ == "__main__":
    unittest.main()
