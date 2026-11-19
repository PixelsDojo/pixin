"""Sharing a published article: an X thread (4-6 tweets) + a Facebook post, into the next list and "Ready to post"; Telegram 'share N' makes them at once."""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import approvals, ready, rules, runner, writer  # noqa: E402

TEXT = ("My guide to farming in Pixels. A farm has 12 slots and the speed boots cost 450 coins in the shop. Plant every slot, water the crops and sell what you do not need. " * 3).strip()
LINK = "https://www.pixelsdojo.xyz/pages/draft-1"
GOOD_FB = ("Big news for Pixels farmers! A new guide is on the Pixels Dojo wiki.\n\n" + "It shows how to plan your farm layout and why every slot counts, in plain steps you can follow today. " * 3 +
           "\n\n#Pixels #PixelsDojo #Farming\n\n" + LINK)


class FacebookRuleTests(unittest.TestCase):
    def test_a_good_post_passes_and_each_rule_catches_its_problem(self):
        self.assertEqual(rules.fb_check(GOOD_FB, LINK), [])
        self.assertTrue(any("characters" in p for p in rules.fb_check("Short #a #b #c " + LINK, LINK)))
        self.assertTrue(any("hashtags" in p for p in rules.fb_check(GOOD_FB.replace("#Pixels #PixelsDojo #Farming", "#One"), LINK)))
        self.assertTrue(any("hashtags" in p for p in rules.fb_check(GOOD_FB.replace("#Pixels #PixelsDojo #Farming", "#a #b #c #d #e #f"), LINK)))
        self.assertTrue(any("links" in p for p in rules.fb_check(GOOD_FB.replace("farm layout", "farm layout https://www.pixelsdojo.xyz/x"), LINK)))
        self.assertTrue(any("last line" in p for p in rules.fb_check(GOOD_FB.replace(LINK, "") + "\n" + LINK + "\n\nThanks!", LINK)))
        self.assertTrue(any("only pixelsdojo.xyz" in p for p in rules.fb_check(GOOD_FB.replace(LINK, "https://example.com/a"), "")))
        self.assertTrue(any("hype" in p for p in rules.fb_check(GOOD_FB.replace("Big news", "Don't miss out"), LINK)))
        self.assertTrue(any("starts with @" in p for p in rules.fb_check("@pixels_online " + GOOD_FB, LINK)))

    def test_the_link_is_moved_to_the_last_line_and_other_links_are_removed(self):
        raw = "See https://pixelspost.substack.com/p/x for more.\n\nA good post about farming.  #Pixels\n\nhttps://www.pixelsdojo.xyz/other"
        out = rules.fb_normalize(raw, LINK)
        self.assertTrue(out.endswith("\n\n" + LINK))
        self.assertEqual(out.count("http"), 1)
        self.assertNotIn("  ", out)


class ShareTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_DATA_DIR"] = os.path.join(self.tmp, "pixin")
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 10, 0).isoformat()                    # 10:00 SAST: the next list is tomorrow's
        self.eng = self.engine()
        self.eng.xf = None

    def make_article(self, text=TEXT):
        self.door_state["inbox"].append({"id": 1, "kind": "article", "ref": "", "title": "", "text": text, "files": []})
        with contextlib.redirect_stdout(io.StringIO()):
            self.eng.sync_inbox()
            self.eng.process_articles()
        self.assertEqual(self.store.article(1)["status"], "done")

    def sent(self):
        return [m["text"] for m in self.tg["sent"]]

    def shares(self, day):
        return [i for i in self.store.items_for(day) if i["slot"] in ("article_x_1", "article_fb_1")]

    def check(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.eng.check_published_articles()

    def test_nothing_happens_while_the_article_is_a_draft_and_both_posts_come_when_she_publishes_it(self):
        self.make_article()
        self.assertEqual(self.check(), 0)                                                                      # still a draft
        self.assertEqual(self.shares("2026-11-19"), [])
        self.door_state["drafts"][0]["status"] = "published"                                                   # she pressed Publish in /admin
        self.assertEqual(self.check(), 1)
        items = {i["slot"]: i for i in self.shares("2026-11-19")}                                              # the next list
        x, fb = items["article_x_1"], items["article_fb_1"]
        tweets = rules.split_thread(x["text"])
        self.assertTrue(4 <= len(tweets) <= 6, len(tweets))
        self.assertEqual((x["kind"], x["platform"]), ("thread", "X"))
        self.assertTrue(tweets[0].endswith("@pixels_online") and not tweets[0].startswith("@"))
        self.assertEqual([("http" in t) for t in tweets], [False] * (len(tweets) - 1) + [True])               # the link only in the last tweet
        self.assertEqual(rules.rule_check(x["text"]), [])
        self.assertEqual((fb["kind"], fb["platform"]), ("post", "Facebook"))
        self.assertEqual(rules.fb_check(fb["text"], LINK), [])
        self.assertTrue(fb["text"].endswith(LINK) and 3 <= len(set(w.lower() for w in __import__("re").findall(r"#\w+", fb["text"]))) <= 5)
        self.assertTrue(any(s.startswith("Article published ✅") and "share 1" in s for s in self.sent()))
        self.assertEqual(self.check(), 0)                                                                      # once only
        self.assertEqual(len(self.shares("2026-11-19")), 2)

    def test_approved_they_go_into_ready_to_post_the_facebook_one_labelled(self):
        self.make_article()
        self.door_state["drafts"][0]["status"] = "published"
        self.check()
        self.store.put("list_day", "2026-11-19")
        self.store.number_items("2026-11-19")
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: "2026-11-19")
        reply = a.handle("yes all")
        self.assertIn("Ready to post: 2 items", reply)
        text = open(ready.FILE).read()
        self.assertIn(" · Facebook post · ", text)
        self.assertIn("Paste this into Facebook", text)
        self.assertIn("**Tweet 1/5**", text)
        self.assertIn(LINK, text)

    def test_share_n_makes_them_right_away_numbered_after_the_items_already_on_the_list(self):
        self.make_article()
        self.store.add_item(self.DAY, "daily", "post", "X", "tip", "gm @pixels_online water crops", writer="p1/m", checker="p2/m")
        self.store.put("list_day", self.DAY)
        self.store.number_items(self.DAY)
        it = runner.intake_mod.Intake(self.store, self.eng.bot, now_fn=lambda: 1.0, on_share=self.eng.share_now)
        with contextlib.redirect_stdout(io.StringIO()):
            reply = it.handle({"update_id": 1, "chat": nf.TG_CHAT, "text": "share 1", "caption": "", "document": None, "photos": []})
        self.assertTrue(any(s.startswith("Making the X thread and the Facebook post") for s in self.sent()))      # an acknowledgement first
        self.assertIn("2. Thread · X", reply)                                                                  # numbered after item 1, which keeps its number
        self.assertIn("3. Post · Facebook", reply)
        self.assertIn("Reply: yes 2 / yes 3", reply)
        self.assertIn("still a DRAFT", reply)                                                                  # not published yet: a warning
        self.assertEqual(self.store.by_number(self.DAY, 1)["slot"], "daily")
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)
        self.assertIn("Ready to post: 2 items", a.handle("yes 2 3"))
        self.assertEqual(self.check(), 0)                                                                      # share N marks it shared: no second round when she publishes
        self.assertIn("I have no article number 9", self.eng.share_now(9))

    def test_a_thread_with_the_wrong_length_is_rewritten_and_one_that_keeps_failing_is_dropped_with_a_reason(self):
        self.make_article(TEXT + " THREADBAD")
        self.door_state["drafts"][0]["status"] = "published"
        self.check()
        x = [i for i in self.shares("2026-11-19") if i["slot"] == "article_x_1"][0]
        self.assertEqual(x["status"], "pending")                                                               # the rewrite had 4 to 6 tweets
        self.assertTrue(4 <= len(rules.split_thread(x["text"])) <= 6)
        self.store.exec("DELETE FROM items")
        self.store.set_article(1, "done", result=dict(self.store.article(1)["result"], shared=False))
        self.store.exec("UPDATE articles SET source = source || ' THREADALWAYSBAD FBALWAYSBAD' WHERE id = 1")
        self.store.exec("UPDATE articles SET edited = NULL WHERE id = 1")                                      # facts from her own text (an older article)
        self.check()
        notes = {i["slot"]: i for i in self.shares("2026-11-19")}
        self.assertEqual({k: v["status"] for k, v in notes.items()}, {"article_x_1": "dropped", "article_fb_1": "dropped"})
        self.assertIn("item dropped, reason: X:", notes["article_x_1"]["text"])
        self.assertIn("item dropped, reason: Facebook:", notes["article_fb_1"]["text"])


if __name__ == "__main__":
    unittest.main()
