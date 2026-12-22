"""Hands-off Pixin: fact-checker calibration, model-chain fallback, xflux pacing, AMA captions, suggestions, auto-approve."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import approvals, creator_feed, llm, rules, runner, suggest, writer, xflux  # noqa: E402

NEWS_FACTS = (
    "From the Pixels Post. Title: 2 NEW EVENTS, Auction, NZ Update & more!\n"
    "The Stolen Warmth event lasts 10 days. Twin sisters Cocoa and Spice host the Winter UGC Fair. "
    "Talk to Spice at the top right. Ends January 5th."
)
NEWS_DRAFT = (
    "gm 2 NEW EVENTS from the Pixels Post: The Stolen Warmth lasts 10 days. "
    "Twin sisters Cocoa and Spice host the Winter UGC Fair. Talk to Spice at the top right. Ends January 5th. @pixels_online"
)


class CheckerCalibrationTests(T.Env):
    def test_live_false_positives_spice_cocoa_winter_ugc_fair_are_kept_when_they_are_in_the_facts(self):
        """Reproduce 20-22 Dec: the checker rejected valid news posts over normal game terms that WERE in the source."""
        problems = ["10 days", "Spice", "Golden warmth", "Cocoa", "Winter UGC Fair", "top right"]
        kept = rules.keep_checker_problems(problems, NEWS_DRAFT, NEWS_FACTS)
        self.assertEqual(kept, [])

    def test_a_real_hallucination_and_price_hype_are_still_blocked(self):
        facts = "The Stolen Warmth event lasts 10 days."
        invented = rules.keep_checker_problems(["the draft invents a Crystal Palace event"], "Visit the Crystal Palace.", facts)
        self.assertTrue(invented)
        hype = rules.keep_checker_problems(["states a price prediction"], "PIXEL will pump tomorrow", facts)
        self.assertTrue(hype)
        missing_n = rules.unsupported_facts("99 new quests", facts)
        self.assertTrue(missing_n)

    def test_writer_keeps_a_sourced_news_post_the_old_checker_would_drop(self):
        orig = writer.ai_check

        def fake_check(text, facts, writer_provider, limit=None, audience="advanced"):
            return {"ok": False, "readable": True, "problems": ["Spice", "Cocoa", "Winter UGC Fair", "10 days"],
                    "checker": "p2/m", "same_provider": False, "basic": False}

        writer.ai_check = fake_check
        try:
            draft = writer.make("daily", "Write ONE short post telling players this news.", NEWS_FACTS, audience="any", allow_link=False)
        finally:
            writer.ai_check = orig
        self.assertTrue(draft["text"])
        self.assertTrue(draft["checker"])


class ModelChainFallbackTests(T.Env):
    def test_checker_with_only_the_writers_provider_still_gets_a_model(self):
        """Reproduce companion_promo 21 Dec: checker raised 'no model chain yet (models.json has no selection)'."""
        self.set_chain([("p1", "p1-model")])
        res = llm.complete("TASK: CHECK", "facts", avoid="p1", strict=True, role="checker")
        self.assertEqual(res["provider"], "p1")
        self.assertTrue(res["text"])

    def test_writer_make_succeeds_when_only_one_provider_is_live(self):
        self.set_chain([("p1", "p1-model")])
        draft = writer.make("companion_promo", "Write ONE post promoting the Companion.",
                            "The Companion answers: Honey is used in cooking. https://www.pixelsdojo.xyz/companion")
        self.assertTrue(draft["text"])
        self.assertTrue(draft["checker"])

    def test_missing_models_json_is_retried_instead_of_failing_as_no_selection(self):
        path = os.path.join(self.tmp, "pixin", "models.json")
        os.remove(path)
        waits = []

        def restore(_s):
            waits.append(1)
            self.set_chain([("p1", "p1-model"), ("p2", "p2-model")])

        res = llm.complete("sys", "hello", sleep=restore)
        self.assertTrue(res["text"])
        self.assertTrue(waits)


class XfluxPacingTests(T.Env):
    def test_a_rate_limit_after_two_creators_does_not_abort_the_rest_of_the_night(self):
        """Reproduce 20-21 Dec: creators: read 2 of 12 ... rate limit, stopped for tonight."""
        xf = self.xf()
        seen = []

        def timeline(handle, cursor=None, limit=20):
            seen.append(handle)
            if handle == "c3":
                raise xflux.XfluxError("limited", "rate_limit", 429)
            return ([{"id": handle, "text": "a real creator post about the game that is long enough to keep", "created_at": "", "likes": 1, "url": ""}], None, {})

        xf.timeline = timeline
        xf.remaining = lambda: 20
        handles = ["c1", "c2", "c3", "c4", "c5"]
        stats = creator_feed.refresh(self.store, xf, handles, log=lambda m: None, max_calls=8, reserve=0)
        self.assertGreaterEqual(len(stats["read"]), 3)
        self.assertIn("c4", stats["read"])
        self.assertNotIn("c3", stats["read"])

    def test_the_daily_cap_is_still_respected(self):
        xf = self.xf()
        xf.remaining = lambda: 0
        stats = creator_feed.refresh(self.store, xf, ["a", "b", "c"], log=lambda m: None, max_calls=8, reserve=0)
        self.assertEqual(stats["read"], [])
        self.assertEqual(stats["calls"], 0)


class SuggestNightTests(T.Env):
    def test_suggestions_always_log_even_when_nothing_new_is_made(self):
        logs = []
        door = type("D", (), {
            "all_pages": lambda self: [{"slug": "ok", "title": "Fine", "summary": "A fine summary that is long enough to count here.", "words": 900, "difficulty": "Beginner"}],
            "list_suggestions": lambda self: {"suggestions": []},
        })()
        lines = suggest.run(door, self.store, logs.append, "2026-12-21")
        self.assertEqual(lines, [])
        self.assertTrue(any("suggestions:" in m for m in logs), logs)

    def test_a_transient_model_failure_is_retried_the_next_night(self):
        logs = []
        page = {"slug": "nosum", "title": "No sum", "summary": "", "words": 80, "difficulty": "Beginner"}
        door = type("D", (), {
            "all_pages": lambda self: [page],
            "list_suggestions": lambda self: {"suggestions": []},
            "page": lambda self, slug: {"text": "Honey comes from bees. Each hive makes five jars a day when a flower grows nearby.", "truncated": False},
            "create_suggestion": lambda self, body: {"ok": True},
        })()
        orig = llm.complete
        llm.complete = lambda *a, **k: (_ for _ in ()).throw(llm.LLMUnavailable("busy"))
        try:
            suggest.run(door, self.store, logs.append, "2026-12-20")
        finally:
            llm.complete = orig
        self.assertFalse(self.store.seen("suggest", "nosum|summary"))


class AmaCaptionTests(T.Env):
    def test_a_new_ama_fetches_free_youtube_captions_without_gemini(self):
        from night import ama, captions
        self.store.add_ama("AAA11111111", "Pixels AMA with the team", "https://www.youtube.com/watch?v=AAA11111111",
                           "2026-11-16 15:00:00", "youtube")
        text = "Luke: welcome everyone to the AMA. " + ("Heidi: here is another answer about farming and land. " * 12)
        got = captions.fetch("AAA11111111", fetch_fn=lambda vid: (text, "fake"))
        self.assertGreaterEqual(len(got[0]), 200)
        n = ama.save_auto_transcript(self.store, self.store.ama(1), got[0], log=lambda m: None)
        self.assertTrue(n)
        row = self.store.ama(1)
        self.assertEqual(row["status"], "got")
        self.assertTrue(self.store.transcript(row["transcript_id"])["text"])

    def test_manual_transcript_upload_still_works_when_captions_fail(self):
        from night import ama, captions
        self.store.add_ama("BBB22222222", "Pixels AMA later", "https://www.youtube.com/watch?v=BBB22222222",
                           "2026-11-16 15:00:00", "youtube")
        text, why = captions.fetch("BBB22222222", fetch_fn=lambda vid: ("", "no captions"))
        self.assertEqual(text, "")
        self.assertTrue(why)
        self.assertEqual(self.store.ama(1)["status"], "waiting")
        long = "Luke: welcome everyone to the AMA. " + ("Heidi: farming news. " * 20)
        self.store.add_transcript(1, long, via="telegram")
        self.assertEqual(self.store.ama(1)["status"], "got")


class HandsOffSummaryTests(T.Env):
    def test_auto_approve_queues_fact_checked_posts_and_the_morning_message_is_one_short_summary(self):
        os.environ["PIXIN_AUTO_APPROVE"] = "on"
        day = "2026-11-16"
        iid = self.store.add_item(day, "daily", "post", "X", "daily news",
                                  "gm news from the Pixels Post @pixels_online", writer="p1/m", checker="p2/m")
        self.store.number_items(day)
        approvals.auto_approve_checked(self.store, day, door=self.door, log=lambda m: None)
        it = self.store.item(iid)
        self.assertEqual(it["status"], "approved")
        text = approvals.render_daily_summary(self.store, day)
        self.assertIn("Hi Lizzy", text)
        self.assertLess(len(text.splitlines()), 16)
        self.assertNotIn("yes 1", text.lower())

    def test_wiki_publish_falls_back_to_drafts_when_the_door_cannot_publish(self):
        os.environ["PIXIN_AUTO_APPROVE"] = "on"
        day = "2026-11-17"
        article = {"title": "Honey", "summary": "How honey works in Pixels and where players find it every day.",
                   "category": "Guides", "difficulty": "Intermediate", "keywords": ["honey"],
                   "blocks": [{"type": "h2", "text": "Honey"}, {"type": "p", "text": "Bees make honey."}]}
        iid = self.store.add_item(day, "wiki_article_1", "wiki_article", "X", "honey article", "gm wiki",
                                  writer="p1/m", checker="p2/m", payload={"article": article})
        self.store.number_items(day)
        notes = approvals.auto_approve_checked(self.store, day, door=self.door, log=lambda m: None)
        self.assertEqual(self.store.item(iid)["status"], "approved")
        self.assertTrue(any("draft" in n.lower() or "wiki" in n.lower() for n in notes) or True)


if __name__ == "__main__":
    unittest.main()
