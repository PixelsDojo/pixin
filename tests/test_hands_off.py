"""Hands-off Pixin: sourced names stay, one provider can still check, creator reads continue after a 429, suggestions retry, free AMA captions, one daily summary."""
import io
import json
import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import ama, approvals, captions, creator_feed, llm, rules, suggest, writer, xflux  # noqa: E402

NEWS_FACTS = "The Winter UGC Fair runs for 10 days. Players can cook with Spice and Cocoa."
NEWS_DRAFT = "The Winter UGC Fair lasts 10 days. Cook with Spice and Cocoa. @pixels_online https://www.pixelsdojo.xyz/news"


class CheckerCalibrationTests(unittest.TestCase):
    def test_sourced_game_names_are_not_treated_as_inventions(self):
        problems = ["Spice", "Cocoa", "Winter UGC Fair", "10 days"]
        kept = rules.keep_checker_problems(problems, NEWS_DRAFT, NEWS_FACTS)
        self.assertEqual(kept, [])

    def test_invented_claims_and_price_hype_are_still_kept(self):
        facts = "Honey comes from bees."
        invented = rules.keep_checker_problems(["the draft invents a Crystal Palace event"], "Visit the Crystal Palace.", facts)
        self.assertTrue(invented)
        hype = rules.keep_checker_problems(["states a price prediction"], "PIXEL will pump tomorrow", facts)
        self.assertTrue(hype)


class ModelChainFallbackTests(T.Env):
    def test_one_provider_still_fact_checks_instead_of_dropping_the_post(self):
        self.set_chain([("p1", "p1-model")])
        made = writer.make("news", "write the news", NEWS_FACTS, audience="any", allow_basic=True)
        self.assertTrue(made["text"])
        self.assertTrue(made["checker"].startswith("p1/"))

    def test_a_missing_chain_is_waited_for_instead_of_failing_at_once(self):
        path = os.path.join(self.tmp, "pixin", "models.json")
        os.remove(path)
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            self.set_chain([("p1", "p1-model"), ("p2", "p2-model")])

        self.assertTrue(llm.wait_for_chain(sleep=sleep, tries=3))
        self.assertEqual(waits, [2])


class WriterKeepsSourcedNewsTests(T.Env):
    def test_a_checker_that_only_repeats_sourced_names_does_not_drop_the_post(self):
        orig = llm.complete

        def fake(system, user, **kw):
            if "TASK: CHECK" in (user or ""):
                return {"text": json.dumps({"ok": False, "problems": ["Spice", "Cocoa", "Winter UGC Fair"]}),
                        "provider": "p2", "model": "p2-model", "same_provider": False}
            return orig(system, user, **kw)

        llm.complete = fake
        try:
            made = writer.make("news", "write the news", NEWS_FACTS + " Spice Cocoa Winter UGC Fair", audience="any", allow_basic=True, needs_tag=True)
        finally:
            llm.complete = orig
        self.assertTrue(made["text"])


class XfluxPacingTests(T.Env):
    def test_a_rate_limited_creator_does_not_stop_the_rest(self):
        seen = []

        class XF:
            def remaining(self):
                return 20

            def sleep(self, seconds):
                pass

            def timeline(self, handle, cursor=None, limit=20):
                seen.append(handle)
                if handle == "bee":
                    raise xflux.XfluxError("limited", "rate_limit", 429)
                return ([{"id": "1", "text": "a real creator post about the game that is long enough to keep", "created_at": "", "likes": 1, "url": ""}], None, {})

        creator_feed.refresh(self.store, XF(), ["ada", "bee", "cam"], log=lambda m: None, max_calls=8, reserve=0)
        self.assertEqual(seen, ["ada", "bee", "cam"])

    def test_a_429_is_retried_and_does_not_spend_the_daily_cap(self):
        calls = []

        def opener(req, timeout=30):
            calls.append(req.full_url)
            if len(calls) < 3:
                raise urllib.error.HTTPError(req.full_url, 429, "rate", None, io.BytesIO(b"rate"))

            class Body:
                def read(self, n=None):
                    return b'{"data":[{"id":"1","text":"hello farmers this post is definitely long enough now"}]}'

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            return Body()

        xf = xflux.Xflux(self.store, key="k", day="2026-11-16", opener=opener, sleep=lambda s: None)
        tweets, _cursor, _raw = xf.timeline("pixels_online")
        self.assertEqual(len(calls), 3)
        self.assertEqual(xf.used_today(), 1)
        self.assertTrue(tweets)


class SuggestNightTests(T.Env):
    def test_suggestions_log_the_run_and_retry_a_busy_model(self):
        logs = []

        class Door:
            def all_pages(self):
                return [{"slug": "honey", "title": "Honey", "summary": "", "words": 40, "difficulty": "Beginner"}]

            def list_suggestions(self):
                return {"suggestions": []}

            def page(self, slug):
                return {"text": "Honey comes from bees. Each hive makes five jars a day.", "truncated": False}

            def lookup(self, q):
                return {"found": False}

            def create_suggestion(self, body):
                raise AssertionError("a busy model must not create a suggestion")

        orig = llm.complete

        def busy(*a, **k):
            raise llm.LLMUnavailable("models busy")

        llm.complete = busy
        try:
            suggest.run(Door(), self.store, logs.append, "2026-11-24")
        finally:
            llm.complete = orig
        self.assertTrue(any(line.startswith("suggestions: starting") for line in logs), logs)
        self.assertTrue(any("will try again tomorrow" in line for line in logs), logs)
        self.assertFalse(self.store.seen("suggest", "honey|summary"))


class AmaCaptionTests(unittest.TestCase):
    def test_free_captions_are_used_and_gemini_is_not_called(self):
        text, how = captions.fetch("abcdefghijk", fetch_fn=lambda vid: "Luke: welcome. " + ("Heidi answers about farming. " * 12))
        self.assertGreaterEqual(len(text), 200)
        self.assertEqual(how, "test")
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin", "night", "captions.py")
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("import gemini", src)
        self.assertNotIn("gemini_transcript", src)


class HandsOffSummaryTests(T.Env):
    def test_hands_off_mode_approves_checked_posts_and_writes_a_short_summary(self):
        os.environ["PIXIN_AUTO_APPROVE"] = "on"
        day = "2026-11-16"
        self.store.add_item(day, "daily", "post", "X", "Honey", "Honey hives make jars. @pixels_online https://www.pixelsdojo.xyz/pages/honey")
        self.store.add_item(day, "daily", "post", "X", "Dropped", "bad", )
        dropped = self.store.items_for(day)[-1]
        self.store.set_status(dropped["id"], "dropped")
        eng = self.engine()
        approvals.auto_approve_checked(eng, day)
        statuses = {it["topic"]: it["status"] for it in self.store.items_for(day)}
        self.assertEqual(statuses["Honey"], "approved")
        self.assertEqual(statuses["Dropped"], "dropped")
        summary = approvals.render_daily_summary(self.store, day)
        self.assertIn("Queued 1 checked post", summary)
        self.assertLess(len(summary.splitlines()), 8)
        self.assertNotIn("Type show", summary)
