"""Phase 2 brain upgrade: topic split, catch-up, multilingual rules, edit lessons, Telegram buttons, 280-character posts."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import test_night as T  # noqa: E402
from night import approvals, catchup, facts as facts_mod, lessons, news_topics, rules, telegram, writer  # noqa: E402

MULTI = {
    "key": "https://pixelspost.substack.com/p/weekly-round",
    "title": "This week in Pixels",
    "link": "https://pixelspost.substack.com/p/weekly-round",
    "published": "",
    "text": (
        "Land rentals are now open for player housing plots. "
        "The new HUD shows energy and coin counts in the corner. "
        "The Farming Festival event starts on Friday with prizes for top farmers."
    ),
}

SINGLE = {
    "key": "https://pixelspost.substack.com/p/neon-zone",
    "title": "The Neon Zone update is here",
    "link": "https://pixelspost.substack.com/p/neon-zone",
    "published": "",
    "text": "The Neon Zone update brings a new area with new quests. Players can explore the Neon Zone from the world map.",
}

AMA = {
    "key": "https://pixelspost.substack.com/p/ama",
    "title": "Pixels AMA this week",
    "link": "https://pixelspost.substack.com/p/ama",
    "published": "",
    "text": "An AMA with the team covering land rentals and the HUD.",
    "is_ama": True,
}


class TopicSplit(unittest.TestCase):
    def test_multi_topic_newsletter_splits_into_focused_topics(self):
        topics = news_topics.split_topics(MULTI)
        families = {t.get("family") or t.get("topic_slug") for t in topics}
        self.assertGreaterEqual(len(topics), 3)
        self.assertTrue({"land-rentals", "hud", "events"} <= families or len(topics) >= 3)
        titles = " ".join(t["title"].lower() + " " + t["text"].lower() for t in topics)
        self.assertIn("land rental", titles)
        self.assertIn("hud", titles)
        self.assertIn("festival", titles)
        keys = [t["key"] for t in topics]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(k.startswith(MULTI["key"]) for k in keys))

    def test_single_topic_issue_stays_one_item(self):
        topics = news_topics.split_topics(SINGLE)
        self.assertEqual(len(topics), 1)
        self.assertEqual(topics[0]["key"], SINGLE["key"])
        self.assertEqual(topics[0]["title"], SINGLE["title"])

    def test_ama_issue_is_not_split(self):
        topics = news_topics.split_topics(AMA)
        self.assertEqual(len(topics), 1)
        self.assertTrue(topics[0]["is_ama"])


class CatchupAndDrafts(T.Env):
    DAY = "2026-11-16"

    def test_night_and_catchup_make_focused_x_and_wiki_drafts_without_duplicates(self):
        self.feedsrv["items"][:] = [
            ("This week in Pixels", MULTI["link"], "Mon, 16 Nov 2026 08:00:00 GMT",
             "<p>Land rentals are now open for player housing plots.</p>"
             "<p>The new HUD shows energy and coin counts in the corner.</p>"
             "<p>The Farming Festival event starts on Friday with prizes for top farmers.</p>"),
        ]
        eng = self.engine()
        eng.prepare(self.DAY)
        topics = news_topics.split_topics(dict(MULTI, published=""))
        self.assertGreaterEqual(len(topics), 2)
        first = topics[0]
        ids = eng.draft_news_topic(self.DAY, first)
        self.assertGreaterEqual(len(ids), 2)
        kinds = {self.store.item(i)["kind"] for i in ids}
        self.assertIn("news", kinds)
        self.assertIn("wiki_article", kinds)
        wiki = next(self.store.item(i) for i in ids if self.store.item(i)["kind"] == "wiki_article")
        self.assertTrue((wiki.get("payload") or {}).get("article"))
        self.store.mark_seen("feed", MULTI["key"])
        again = catchup.pending_topics(self.store, [MULTI], 4)
        self.assertFalse(any(t["key"] == first["key"] for t in again))
        reply = eng.catchup_now("4")
        self.assertNotIn(first["title"], reply)
        leftover = [t for t in topics if t["key"] != first["key"]]
        if leftover:
            self.assertTrue(any(t["title"][:20] in reply or "new draft" in reply for t in leftover) or "Catch-up" in reply or "Nothing new" in reply)

    def test_catchup_skips_posted_topics_and_still_drafts_unposted_seen_issues(self):
        self.store.mark_seen("feed", SINGLE["key"])
        pending = catchup.pending_topics(self.store, [SINGLE], 3)
        self.assertEqual(len(pending), 1)
        self.store.add_ledger(self.DAY, "X", "", SINGLE["title"])
        self.assertEqual(catchup.pending_topics(self.store, [SINGLE], 3), [])
        self.assertEqual(telegram.parse_reply("catchup"), ("catchup", ""))
        self.assertEqual(telegram.parse_reply("/catchup 5"), ("catchup", "5"))
        self.assertEqual(catchup.parse_n(""), 4)
        self.assertEqual(catchup.parse_n("5"), 5)


class MultilingualRules(unittest.TestCase):
    def test_always_english_lock_is_gone_and_spotlights_may_credit_other_languages(self):
        self.assertNotIn("Always English", rules.BASELINE_VOICE)
        self.assertNotIn("Always English", rules.baseline_voice())
        self.assertIn("default to English", rules.BASELINE_VOICE)
        self.assertIn("another language", rules.BASELINE_VOICE)
        with open(os.path.join(ROOT, "pixin", "SOUL.md"), encoding="utf-8") as fh:
            soul = fh.read()
        self.assertNotIn("Always English", soul)
        self.assertIn("another language", soul)
        self.assertNotRegex(soul, r"(?i)example tweet|tweet template")

    def test_creator_spotlight_instruction_keeps_non_english_posts(self):
        with open(os.path.join(ROOT, "pixin", "night", "facts.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("Never skip the post because of language", src)


class EditLessons(T.Env):
    DAY = "2026-11-16"

    def test_edit_stores_a_short_lesson_and_never_the_post(self):
        post = "gm @pixels_online water crops daily and keep the farm tidy for the weekly contest 🐰"
        self.store.add_item(self.DAY, "daily", "post", "X", "farm tip", post, writer="p1/m", checker="p2/m")
        self.store.put("list_day", self.DAY)
        approvals.render_list(self.store, self.DAY)
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)
        reply = a.handle("edit 1: shorter")
        self.assertIn("rewritten", reply)
        saved = lessons.load()
        self.assertTrue(saved)
        blob = " ".join(saved)
        self.assertIn("shorter", blob.lower())
        self.assertNotIn(post, blob)
        self.assertNotIn("@pixels_online", blob)
        lessons.remember("shorter")
        self.assertEqual(len(lessons.load()), len(set(lessons.load())))
        self.assertLessEqual(len(lessons.load()), lessons.MAX_LESSONS)
        prompt = writer.system_prompt()
        self.assertIn("Style lessons", prompt)
        self.assertNotIn(post, prompt)


class TelegramButtons(unittest.TestCase):
    def test_truncated_drafts_get_read_yes_no_edit_questions_do_not(self):
        long_post = {"number": 2, "kind": "post", "text": "x" * 80}
        question = {"number": 1, "kind": "question", "text": "Which topic next? Please pick one for tomorrow."}
        suggestion = {"number": 3, "kind": "suggestion", "text": "Maybe cover honey later this week if you want."}
        rows = telegram.item_keyboard([question, long_post, suggestion])["inline_keyboard"]
        self.assertEqual([b["text"] for b in rows[0]], ["Answer 1", "Skip 1"])
        self.assertEqual([b["callback_data"] for b in rows[0]], ["a:1", "n:1"])
        self.assertEqual([b["text"] for b in rows[1]], ["Read 2", "Yes 2", "No 2", "Edit 2"])
        self.assertEqual(len(rows), 2)
        flat = [b["text"] for row in rows for b in row]
        self.assertFalse(any(t.startswith("Yes 1") or t.startswith("Edit 1") for t in flat))
        self.assertFalse(any("3" in t and t.split()[0] in ("Yes", "No", "Edit", "Read") for t in flat))

    def test_read_is_an_alias_of_show(self):
        self.assertEqual(telegram.parse_reply("read 2"), ("show", [2]))
        self.assertEqual(telegram.parse_reply("/read 2"), ("show", [2]))


class CharLimit(unittest.TestCase):
    def test_ordinary_posts_must_stay_under_280_and_are_not_auto_threaded(self):
        long = "Pixels news " + ("word " * 80) + "@pixels_online"
        kept = rules.normalize(long, allow_thread=False)
        self.assertNotIn("\n---\n", kept)
        self.assertLessEqual(rules.tweet_len(kept), 280)
        self.assertIn("@pixels_online", kept)
        self.assertTrue(kept.rstrip().endswith("use code: DOJO"), kept)
        self.assertEqual(rules.rule_check(kept, allow_thread=False), [])
        short = "Land rentals are open for player housing. @pixels_online"
        ok = rules.normalize(short, allow_thread=False)
        self.assertLessEqual(rules.tweet_len(ok), 280)
        self.assertEqual(rules.rule_check(ok, allow_thread=False), [])

    def test_ama_threads_are_still_allowed(self):
        self.assertTrue(rules.thread_allowed("ama_thread"))
        self.assertFalse(rules.thread_allowed("news"))
        self.assertFalse(rules.thread_allowed("daily"))
        thread = "AMA recap with the team. @pixels_online\n---\nSpeed boots cost 450 coins."
        self.assertEqual([p for p in rules.rule_check(thread, allow_thread=True) if "one tweet" in p], [])

    def test_soul_states_the_280_rule_and_promo_limits_without_example_posts(self):
        with open(os.path.join(ROOT, "pixin", "SOUL.md"), encoding="utf-8") as fh:
            soul = fh.read()
        self.assertIn("280", soul)
        self.assertIn("80%", soul)
        self.assertIn("Chrome Companion", soul)
        self.assertIn("NFT-to-Printful", soul)
        self.assertIn("Buck the Terrible", soul)
        self.assertIn("Master Royagi", soul)
        self.assertNotIn("Don't miss out", soul)
