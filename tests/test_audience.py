"""The audience rule ("mid to advanced") is only for topics Pixin picks himself; the owner's own articles, AMA content, news and anything she asked for are always written."""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import article_share, calendar, facts as facts_mod, llm, rules, runner, writer  # noqa: E402

TEXT = ("My guide to the new HUD in Pixels. A farm has 12 slots and the speed boots cost 450 coins in the shop. Plant every slot, water the crops and sell what you do not need. " * 3).strip()


class RulesTextTests(T.Env):
    def test_the_audience_line_is_only_in_the_rules_of_posts_pixin_picks(self):
        self.assertIn("mid to advanced", rules.rules_for("advanced"))
        self.assertIn("TOO BASIC", rules.rules_for("advanced"))
        self.assertNotIn("AUDIENCE", rules.rules_for("any"))
        self.assertNotIn("TOO BASIC", rules.rules_for("any"))
        self.assertIn("new to Pixels", rules.rules_for("beginner"))
        self.assertNotIn("TOO BASIC", rules.rules_for("beginner"))
        self.assertEqual(rules.RULES, rules.rules_for("advanced"))                      # what Pixin's own picks have always had
        self.assertNotIn("mid to advanced", writer.system_prompt("Facebook"))
        self.assertNotIn("mid to advanced", writer.system_prompt("X", "any"))

    def test_the_checker_is_not_told_to_reject_basics_unless_it_is_one_of_pixins_own_picks(self):
        seen = []
        orig = llm.complete
        llm.complete = lambda system, user, **kw: (seen.append((system, user)) or {"text": '{"ok": true, "basic": true, "problems": []}', "provider": "p2", "model": "m", "same_provider": False})
        try:
            adv = writer.ai_check("x", "facts", "p1")
            anyone = writer.ai_check("x", "facts", "p1", audience="any")
        finally:
            llm.complete = orig
        self.assertIn("mid to advanced", seen[0][1])
        self.assertNotIn("mid to advanced", seen[1][1])
        self.assertIn("basic is always false", seen[1][1])
        self.assertTrue(adv["basic"])


class WriterTests(T.Env):
    def test_a_basic_looking_topic_is_still_written_for_the_owners_content_and_still_blocked_for_pixins_picks(self):
        # BASICTEST makes the fake checker answer "basic: true" and TOOBASIC-ONLY makes the fake writer answer TOO BASIC
        with self.assertRaises(writer.TooBasic):
            writer.make("daily", "write a tip", "TOOBASIC-ONLY facts")                                    # Pixin's own pick: refused
        d = writer.make("news_x", "write", "BASICTEST water crops daily. Plant every slot.", audience="any")
        self.assertTrue(d["text"])                                                                          # any other kind: written, whatever the checker says about level
        with self.assertRaises(writer.TooBasic):
            writer.make("daily", "write a tip", "BASICTEST water crops daily.")
        self.assertTrue(writer.make("daily", "write a tip", "BASICTEST water crops daily.", audience="beginner")["text"])

    def test_the_too_basic_list_blocks_pixins_picks_only(self):
        terms = ["water crops"]
        with self.assertRaises(writer.TooBasic):
            writer.make("daily", "write a tip", "Water crops daily.", basic_terms=terms)                    # his pick, on the list
        self.assertTrue(writer.make("daily", "write a tip", "Water crops daily.", basic_terms=terms, audience="any")["text"])
        self.assertTrue(writer.make("daily", "write a tip", "Water crops daily.", basic_terms=terms, audience="beginner")["text"])


class EngineTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_DATA_DIR"] = os.path.join(self.tmp, "pixin")
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 10, 0).isoformat()
        self.eng = self.engine()
        self.eng.xf = None

    def facts(self, feed=None):
        return facts_mod.Facts(self.store, self.door, self.xf(day=self.DAY), feed or [], self.DAY, lambda m: None)

    def article(self, level="", text=TEXT):
        self.door_state["inbox"].append({"id": 1, "kind": "article", "ref": level, "title": "Pixels New HUD Update", "text": text, "files": []})
        with contextlib.redirect_stdout(io.StringIO()):
            self.eng.sync_inbox()
            self.eng.process_articles()

    def test_the_level_chosen_on_the_form_is_the_articles_level_and_it_is_confirmed(self):
        self.article(level="Beginner")
        a = self.store.article(1)
        self.assertEqual((a["level"], a["status"]), ("Beginner", "done"))
        self.assertEqual(self.door_state["drafts"][0].get("difficulty", "Beginner"), "Beginner")
        self.assertTrue(any(m["text"].startswith("Article received ✅ (") and "level Beginner" in m["text"] for m in self.tg["sent"]))
        self.assertEqual(article_share.audience_for(a), "beginner")

    def test_no_level_chosen_lets_pixin_decide_and_the_share_is_never_refused_as_basic(self):
        self.article(level="")
        self.assertEqual(self.store.article(1)["level"] or "", "")
        self.door_state["drafts"][0]["status"] = "published"
        # the exact bug: the checker calls the topic "beginner basics" and the model answers TOO BASIC. For her own article it is always shared.
        self.store.exec("UPDATE articles SET source = source || ' BASICTEST TOOBASIC-ONLY' WHERE id = 1")
        self.store.exec("UPDATE articles SET edited = NULL WHERE id = 1")
        with contextlib.redirect_stdout(io.StringIO()):
            self.eng.check_published_articles()
        items = {i["slot"]: i for i in self.store.items_for("2026-11-19") if i["slot"].startswith("article_")}
        self.assertEqual({k: v["status"] for k, v in items.items()}, {"article_x_1": "pending", "article_fb_1": "pending"})
        self.assertNotIn("beginner basics", " ".join(i["text"] for i in items.values()))

    def test_share_n_redo_makes_the_thread_and_the_facebook_post_again(self):
        self.article()
        self.door_state["drafts"][0]["status"] = "published"
        it = runner.intake_mod.Intake(self.store, self.eng.bot, now_fn=lambda: 1.0, on_share=self.eng.share_now)
        msg = lambda t: {"update_id": 1, "chat": nf.TG_CHAT, "text": t, "caption": "", "document": None, "photos": []}
        with contextlib.redirect_stdout(io.StringIO()):
            first = it.handle(msg("share 1"))
            again = it.handle(msg("share 1 redo"))
            third = it.handle(msg("share 1 again"))
        for r in (first, again, third):
            self.assertIn("Thread · X", r)
            self.assertIn("Post · Facebook", r)
        day = self.store.get("list_day")
        pending = [i for i in self.store.items_for(day) if i["slot"] in ("article_x_1", "article_fb_1") and i["status"] == "pending"]
        self.assertEqual(len(pending), 2)                                                                  # the redo replaced the undecided ones: no duplicates

    def test_news_ama_content_and_promos_are_written_for_any_level_only_tips_and_the_idea_bank_are_advanced(self):
        f = self.facts()
        self.assertEqual(f.tip()["audience"], "advanced")
        self.assertEqual(f.nft_promo()["audience"], "any")
        self.assertEqual(f.week_ahead()["audience"] if f.week_ahead()["ok"] else "any", "any")
        self.assertEqual(f.companion_promo().get("audience", "any"), "any")
        import email.utils
        import time as _t
        news = self.facts([{"key": "n1", "title": "HUD update", "link": "https://x", "published": email.utils.formatdate(_t.time() - 3600, usegmt=True), "text": "The new HUD is live. " * 20}])
        spec = news.daily()
        self.assertEqual(spec["audience"], "any")
        self.assertEqual(news.creator_spotlight().get("audience", "any"), "any")

    def test_the_weekly_beginner_tip_uses_a_beginner_page_for_beginners_and_ignores_the_too_basic_list(self):
        self.door_state["pages"].append({"slug": "first-steps", "title": "First steps", "summary": "Your first day.", "category": "Guides", "difficulty": "Beginner",
                                         "updated_at": "2026-01-01 10:00:00", "text": "Plant seeds in soil and water them. " * 40, "words": 200, "keywords": ""})
        f = self.facts()
        self.store.add_too_basic("First steps", "test")                                                     # the never-post list does not apply to this slot
        self.assertFalse(f.tip()["topic"].endswith("First steps"))                                          # ... but it keeps beginner pages out of the daily tips
        spec = f.beginner_tip()
        self.assertTrue(spec["ok"], spec)
        self.assertEqual((spec["audience"], spec["topic"]), ("beginner", "beginner tip First steps"))
        self.assertIn("NEW to Pixels", spec["instruction"])
        self.assertIn("/pages/first-steps", spec["link"])
        # the slot goes through the normal night: a post, written for beginners, not refused as "basic", numbered like any other
        os.environ["PIXIN_NIGHT_NOW"] = T.at("2026-11-28", 10, 0).isoformat()
        eng = self.engine()
        eng.xf = None
        eng.prepare("2026-11-28")
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_slots("2026-11-28")
        item = [i for i in self.store.items_for("2026-11-28") if i["slot"] == "beginner_tip"][0]
        self.assertEqual((item["kind"], item["status"]), ("post", "pending"))
        self.assertEqual(rules.rule_check(item["text"]), [])


if __name__ == "__main__":
    unittest.main()
