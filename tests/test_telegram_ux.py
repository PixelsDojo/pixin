"""Telegram chat UX from Lizzy's 18-24 Dec log: natural replies, tap buttons, HTML entities, false events, repeat nag questions."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import approvals, events, facts as facts_mod, runner, sources, telegram, xflux  # noqa: E402

DAY = "2026-12-19"
RECAP = "🎄 The final Pixels livestream of 2026 was full of winter fun, surprises &amp; big updates!"
LAND = "A tour my @pixels_online land: #4022 I combine in-game items, event collectibles and UGC"
TIP_NAG = "I have used up all the advanced wiki pages for tips. Which advanced topic should I cover next? Type: note N: <topic>"
WEEK_NAG = "I have no events or news for the week-ahead post. What is happening this week? Type: note N: <what is on>"


class ParseNatural(unittest.TestCase):
    def test_existing_shortcuts_still_parse(self):
        self.assertEqual(telegram.parse_reply("show 1"), ("show", [1]))
        self.assertEqual(telegram.parse_reply("yes 1"), ("yes", [1]))
        self.assertEqual(telegram.parse_reply("no 1"), ("no", [1]))
        self.assertEqual(telegram.parse_reply("note 1: honey farming"), ("note", [1], "honey farming"))
        self.assertEqual(telegram.parse_reply("event skip 13"), ("unknown",))          # events stay in intake / events.handle

    def test_forgiving_variants(self):
        self.assertEqual(telegram.parse_reply("approve 1"), ("yes", [1]))
        self.assertEqual(telegram.parse_reply("skip 1"), ("no", [1]))
        self.assertEqual(telegram.parse_reply("show #2"), ("show", [2]))
        self.assertEqual(telegram.parse_reply("ok 1"), ("yes", [1]))
        self.assertEqual(telegram.parse_reply("yes 1: guilds let players team up")[0], "yes")


class HtmlAndEvents(unittest.TestCase):
    def test_tweet_text_decodes_html_entities(self):
        got = xflux.extract_tweets({"data": [{"id": "9", "text": RECAP}]})
        self.assertEqual(len(got), 1)
        self.assertIn("surprises & big updates", got[0]["text"])
        self.assertNotIn("&amp;", got[0]["text"])

    def test_rss_plain_still_decodes_entities(self):
        self.assertEqual(sources.plain("winter fun, surprises &amp; big updates!"), "winter fun, surprises & big updates!")

    def test_livestream_recap_and_land_tour_are_not_upcoming_events(self):
        self.assertFalse(sources.is_event({"title": RECAP, "text": RECAP}))
        self.assertFalse(sources.is_event({"title": sources.plain(RECAP), "text": sources.plain(RECAP)}))
        self.assertFalse(sources.is_event({"title": LAND, "text": LAND}))
        self.assertFalse(sources.is_event({"title": "Live stream recap: it was full of fun", "text": "missed the stream? replay here"}))
        self.assertFalse(sources.is_event({"title": "check out my land in Pixels", "text": "tour of the farm"}))
        self.assertTrue(sources.is_event({"title": "Farming Festival event starts Nov 25"}))
        self.assertTrue(sources.is_event({"title": "Halloween tournament starts Nov 28"}))


class DetectFilter(T.Env):
    def test_detect_skips_the_logged_false_positives_and_unescapes_titles(self):
        today = datetime.date(2026, 12, 19)
        feed = [
            {"key": "x:13", "title": RECAP[:90], "text": RECAP, "link": "https://twitter.com/pixels_online/status/13",
             "is_event": True, "is_ama": False},
            {"key": "x:14", "title": LAND[:90], "text": LAND, "link": "https://twitter.com/pixels_online/status/14",
             "is_event": True, "is_ama": False},
            {"key": "x:15", "title": "Tournament starts Dec 28 &amp; prizes", "text": "The tournament event starts Dec 28 at 15:00 UTC.",
             "link": "https://twitter.com/pixels_online/status/15", "is_event": True, "is_ama": False},
        ]
        new = events.detect(self.store, feed, today, log=lambda m: None)
        titles = [r["title"] for r in new]
        self.assertEqual(len(new), 1)
        self.assertIn("Tournament starts Dec 28 & prizes", titles[0])
        self.assertNotIn("&amp;", titles[0])
        alert = events.alert_text(new)
        self.assertNotIn("&amp;", alert)
        self.assertIn("Tournament starts Dec 28 & prizes", alert)


class EventSkipWords(T.Env):
    def test_natural_event_skip_phrases(self):
        n = self.store.add_event("e13", "Land tour", "", "", "")
        now = datetime.datetime(2026, 12, 19, 9, 0, tzinfo=__import__("night.calendar", fromlist=["SAST"]).SAST)
        today = now.date()
        self.assertIn("skipped", events.handle(self.store, "skip event %d" % n, today, now).lower())
        n2 = self.store.add_event("e14", "Recap", "", "", "")
        self.assertIn("skipped", events.handle(self.store, "not an event %d" % n2, today, now).lower())
        self.assertEqual(self.store.event(n)["status"], "skipped")
        self.assertEqual(self.store.event(n2)["status"], "skipped")


class QuestionReplies(T.Env):
    def setUp(self):
        super().setUp()
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: DAY)
        self.store.add_item(DAY, "hints_or_board", "question", "—", "wiki tip",
                            "I have used up all the advanced wiki pages for tips. Which advanced topic should I cover next?")
        self.store.put("list_day", DAY)
        approvals.render_list(self.store, DAY)

    def test_yes_1_on_a_question_does_not_repeat_the_rigid_error(self):
        first = self.a.handle("yes 1")
        second = self.a.handle("yes 1")
        third = self.a.handle("plain farming tip about guilds")
        for reply in (first, second):
            self.assertNotIn("is a question, not a post", reply)
        self.assertEqual(self.store.by_number(DAY, 1)["status"], "answered")
        self.assertIn("guilds", (self.store.get("note_%s_1" % DAY) or "").lower() + third.lower())

    def test_plain_text_answers_the_open_question(self):
        reply = self.a.handle("Cover guild halls next")
        self.assertNotIn("did not get that", reply)
        self.assertNotIn("is a question, not a post", reply)
        self.assertEqual(self.store.by_number(DAY, 1)["status"], "answered")
        self.assertIn("guild halls", self.store.get("note_%s_1" % DAY))

    def test_yes_with_an_answer_is_accepted(self):
        reply = self.a.handle("yes 1: cover the guild hall this week")
        self.assertNotIn("is a question, not a post", reply)
        self.assertEqual(self.store.by_number(DAY, 1)["status"], "answered")
        self.assertIn("guild hall", self.store.get("note_%s_1" % DAY))

    def test_note_shortcut_still_works(self):
        self.assertIn("noted", self.a.handle("note 1: bees and honey").lower())
        self.assertEqual(self.store.by_number(DAY, 1)["status"], "answered")


class Buttons(T.Env):
    def test_list_buttons_are_show_approve_skip_or_answer_skip(self):
        post = {"number": 2, "kind": "post"}
        question = {"number": 1, "kind": "question"}
        rows = telegram.item_keyboard([question, post])["inline_keyboard"]
        self.assertEqual([b["text"] for b in rows[0]], ["Answer 1", "Skip 1"])
        self.assertEqual([b["callback_data"] for b in rows[0]], ["a:1", "n:1"])
        self.assertEqual([b["text"] for b in rows[1]], ["Read 2", "Yes 2", "No 2", "Edit 2"])
        self.assertEqual([b["callback_data"] for b in rows[1]], ["s:2", "y:2", "n:2", "e:2"])

    def test_event_alert_has_skip_buttons_and_decoded_text(self):
        n = self.store.add_event("k", "winter fun, surprises &amp; big updates!", "https://x/y", "", "")
        sent = []

        class Bot:
            def send(self, text, reply_markup=None):
                sent.append((text, reply_markup))
                return 1

        self.assertEqual(events.send_alerts(self.store, Bot()), 1)
        text, markup = sent[0]
        self.assertNotIn("&amp;", text)
        self.assertIn("surprises & big updates", text)
        buttons = markup["inline_keyboard"][0]
        self.assertEqual(buttons[0]["callback_data"], "k:%d" % n)
        self.assertIn("Skip", buttons[0]["text"])

    def test_callback_show_approve_skip_answer_and_event_skip(self):
        self.store.put("list_day", DAY)
        self.store.add_item(DAY, "daily", "post", "X", "Honey", "Honey hives are sweet and this line is long enough to keep")
        q = self.store.add_item(DAY, "hints_or_board", "question", "—", "wiki tip", "Which topic next?")
        approvals.render_list(self.store, DAY)
        items = {it["kind"]: it["number"] for it in self.store.items_for(DAY, "pending")}
        ev = self.store.add_event("ev", "Farming Festival", "", "", "")
        eng = self.engine()
        self.assertIn("Honey", eng.button("s:%d" % items["post"]))
        self.assertIn("question", eng.button("a:%d" % items["question"]).lower())
        self.tg["queue"].append({"update_id": 700, "callback_query": {"id": "cb-show", "data": "s:%d" % items["post"],
                                                                      "message": {"chat": {"id": int(nf.TG_CHAT)}}}})
        self.tg["queue"].append({"update_id": 701, "callback_query": {"id": "cb-skip-ev", "data": "k:%d" % ev,
                                                                      "message": {"chat": {"id": int(nf.TG_CHAT)}}}})
        self.tg["queue"].append({"update_id": 702, "callback_query": {"id": "cb-approve", "data": "y:%d" % items["post"],
                                                                      "message": {"chat": {"id": int(nf.TG_CHAT)}}}})
        eng.poll_once(timeout=0)
        self.assertEqual(self.store.by_number(DAY, items["post"])["status"], "approved")
        self.assertEqual(self.store.event(ev)["status"], "skipped")
        self.assertIn("cb-show", self.tg.get("answered", []))
        self.assertIn("cb-skip-ev", self.tg.get("answered", []))
        self.assertIn("cb-approve", self.tg.get("answered", []))
        self.assertEqual(self.store.item(q)["status"], "pending")


class NagCooldown(T.Env):
    def test_repeat_fallback_questions_are_suppressed_for_a_week(self):
        self.store.add_item("2026-12-19", "hints_or_board", "question", "—", "wiki tip", TIP_NAG)
        self.store.add_item("2026-12-20", "week_ahead", "question", "—", "week ahead", WEEK_NAG)
        self.assertTrue(facts_mod.repeat_fallback(self.store, TIP_NAG, "2026-12-21"))
        self.assertTrue(facts_mod.repeat_fallback(self.store, WEEK_NAG, "2026-12-21"))
        self.assertFalse(facts_mod.repeat_fallback(self.store, TIP_NAG, "2026-12-27"))
        self.assertFalse(facts_mod.repeat_fallback(self.store, "For the Honey article I do not have enough information.", "2026-12-21"))

    def test_slots_do_not_ask_the_same_fallback_again_within_seven_days(self):
        # Sat 19 Dec asked the wiki-tip fallback; Mon 21 Dec daily() falls back to the same tip question when there is no news.
        self.store.add_item("2026-12-19", "hints_or_board", "question", "—", "wiki tip", TIP_NAG)
        later = "2026-12-21"
        eng = self.engine()
        eng.prepare(later)
        eng.facts.for_slot = lambda slot: {"ok": False, "topic": "wiki tip", "ask": TIP_NAG} if slot == "daily" else {
            "ok": True, "topic": slot, "facts": "Wiki page facts. " * 40, "instruction": "Write one tip.", "link": ""}
        self.store.add_item(later, "companion_promo", "post", "X", "companion", "already made companion")
        eng.step_slots(later)
        texts = [it["text"] for it in self.store.items_for(later) if it["kind"] == "question"]
        self.assertEqual(texts, [])


class IntakeEventSkip(T.Env):
    def test_skip_event_and_not_an_event_reach_the_event_handler(self):
        n = self.store.add_event("z", "Player land tour", "", "", "")
        eng = self.engine()
        self.tg["inject"](nf.TG_CHAT, "not an event %d" % n)
        eng.poll_once(timeout=0)
        self.assertEqual(self.store.event(n)["status"], "skipped")
        self.assertTrue(any("skipped" in m["text"].lower() or "not" in m["text"].lower() for m in self.tg["sent"]))


if __name__ == "__main__":
    unittest.main()
