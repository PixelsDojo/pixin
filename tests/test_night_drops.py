"""Night drafts that were dropped on 28 Dec 2026: over-long single tweets, emoji overflow, fact-check provider budget/429, AMA and news retries."""
import contextlib
import io
import json
import os
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import fake_provider  # noqa: E402
import test_night as T  # noqa: E402
from test_ama_content import BODY  # noqa: E402
from night import ama_content, behaviour, llm, rules, runner, writer  # noqa: E402


LONG_NEWS = (
    "From the Pixels Post: the Farming Festival event starts on Friday with prizes for the top farmers. "
    "Players can join the festival races, collect the event tokens, and spend those tokens in the festival shop. "
    "The team also confirmed that the festival lasts the whole weekend and that every farmer who finishes the "
    "opening quest gets a starter pack. Extra details about the schedule, the prize table, the token shop, "
    "and the weekend timetable make this post far too long for one tweet. @pixels_online"
)
EMOJI_NEWS = "Shop news 🐰🌱🔥⭐🎉🏆 from the Pixels Post: speed boots cost 450 coins. #Pixels #Shop #Boots #Sale @pixels_online"
FACTS = ("From the Pixels Post (official, confirmed). The Farming Festival event starts on Friday with prizes for the top farmers. "
         "Players can join the festival races, collect the event tokens, and spend those tokens in the festival shop. "
         "The team also confirmed that the festival lasts the whole weekend and that every farmer who finishes the opening quest "
         "gets a starter pack. Extra details about the schedule, the prize table, the token shop, and the weekend timetable. "
         "Speed boots cost 450 coins. Shop news.")


class PromptAndFit(unittest.TestCase):
    def test_single_tweet_slots_are_told_to_write_one_short_tweet(self):
        news = writer.write_prompt("news", "Write ONE short news post.", FACTS)
        daily = writer.write_prompt("companion_promo", "Write a tip.", FACTS)
        ama = writer.write_prompt("ama_thread", "Write an AMA recap.", FACTS)
        for prompt in (news, daily):
            low = prompt.lower()
            self.assertIn("one", low)
            self.assertTrue("280" in prompt or "one short tweet" in low or "one tweet" in low, prompt)
            self.assertNotIn("separate tweets with a line containing ---", prompt)
            self.assertNotIn("a longer post is written as a thread", prompt.lower())
        self.assertIn("---", ama)
        self.assertTrue(rules.thread_allowed("ama_thread"))
        self.assertFalse(rules.thread_allowed("news"))
        self.assertFalse(rules.thread_allowed("companion_promo"))

    def test_rules_core_does_not_tell_every_slot_that_a_long_post_becomes_a_thread(self):
        core = rules.RULES_CORE.lower()
        self.assertNotIn("a longer post is written as a thread", core)

    def test_behaviour_override_still_gets_the_single_tweet_instruction(self):
        tmp = os.path.join(os.environ.get("TMPDIR") or "/tmp", "pixin-behaviour-drops")
        os.makedirs(tmp, exist_ok=True)
        old = os.environ.get("PIXIN_BEHAVIOUR_DIR")
        os.environ["PIXIN_BEHAVIOUR_DIR"] = tmp
        try:
            override = rules.RULES_CORE + "\n- a longer post is written as a thread (tweets separated by a line with ---)."
            with open(os.path.join(tmp, "rules-core.md"), "w", encoding="utf-8") as fh:
                fh.write(override + "\n" + ("Keep posts factual. " * 4))
            with open(os.path.join(tmp, "voice.md"), "w", encoding="utf-8") as fh:
                fh.write(rules.BASELINE_VOICE + " A longer post may become a thread.\n")
            system = writer.system_prompt(slot="news")
            prompt = writer.write_prompt("news", "Write ONE short news post.", FACTS)
            blob = (system + "\n" + prompt).lower()
            self.assertIn("one tweet", blob)
            self.assertTrue("280" in blob or "one short tweet" in blob)
            self.assertIn("do not write a thread", blob)
        finally:
            if old is None:
                os.environ.pop("PIXIN_BEHAVIOUR_DIR", None)
            else:
                os.environ["PIXIN_BEHAVIOUR_DIR"] = old

    def test_normalize_trims_a_long_single_tweet_and_keeps_the_tag(self):
        long = LONG_NEWS
        self.assertGreater(rules.tweet_len(long), 280)
        kept = rules.normalize(long, allow_thread=False, allow_link=False)
        self.assertNotIn("\n---\n", kept)
        self.assertLessEqual(rules.tweet_len(kept), 280)
        self.assertTrue(kept.rstrip().endswith("@pixels_online"), kept)
        self.assertEqual(rules.rule_check(kept, allow_thread=False), [])
        self.assertTrue(kept.split()[0] in long)

    def test_normalize_drops_extra_emojis_and_hashtags_on_a_single_tweet(self):
        kept = rules.normalize(EMOJI_NEWS, allow_thread=False, allow_link=False)
        self.assertLessEqual(len(rules.EMOJI.findall(kept)), rules.MAX_EMOJI)
        self.assertLessEqual(len(rules.re.findall(r"(?<!\w)#\w+", kept)), rules.MAX_HASHTAGS)
        self.assertIn("@pixels_online", kept)
        self.assertEqual([p for p in rules.rule_check(kept, allow_thread=False) if "emoji" in p or "hashtag" in p], [])

    def test_thread_slots_still_split_a_long_post(self):
        long = "@pixels_online " + " ".join("Sentence number %d tells you one more thing about farming." % i for i in range(12))
        t = rules.normalize(long, allow_thread=True, allow_link=False)
        tweets = rules.split_thread(t)
        self.assertGreater(len(tweets), 1)
        self.assertTrue(all(rules.tweet_len(x) <= 280 for x in tweets))


class WriterFit(T.Env):
    def test_a_long_single_tweet_is_trimmed_in_code_and_the_trimmed_text_is_fact_checked(self):
        writes, checks = [], []
        orig = llm.complete

        def fake(system, user, **kw):
            if "TASK: CHECK" in user:
                checks.append(user)
                return {"text": '{"ok": true, "problems": []}', "provider": "p2", "model": "p2-model", "same_provider": False}
            writes.append(user)
            return {"text": LONG_NEWS, "provider": "p1", "model": "p1-model", "same_provider": False}

        llm.complete = fake
        try:
            draft = writer.make("news", "Write ONE short news post.", FACTS, audience="any", allow_link=False)
        finally:
            llm.complete = orig
        self.assertEqual(len(writes), 1, writes)                         # no LLM rewrite for length
        self.assertEqual(len(checks), 1, checks)
        self.assertLessEqual(rules.tweet_len(draft["text"]), 280)
        self.assertIn("@pixels_online", draft["text"])
        self.assertIn(draft["text"], checks[0])                          # fact-check the final trimmed text
        self.assertNotIn(LONG_NEWS, checks[0])
        self.assertEqual(draft["writer"].split("/")[0], "p1")
        self.assertEqual(draft["checker"].split("/")[0], "p2")

    def test_too_many_emojis_are_fixed_in_code_without_a_rewrite(self):
        writes = []
        orig = llm.complete

        def fake(system, user, **kw):
            if "TASK: CHECK" in user:
                return {"text": '{"ok": true, "problems": []}', "provider": "p2", "model": "p2-model", "same_provider": False}
            writes.append(user)
            return {"text": EMOJI_NEWS, "provider": "p1", "model": "p1-model", "same_provider": False}

        llm.complete = fake
        try:
            draft = writer.make("news", "Write ONE short news post.", FACTS, audience="any", allow_link=False)
        finally:
            llm.complete = orig
        self.assertEqual(len(writes), 1)
        self.assertLessEqual(len(rules.EMOJI.findall(draft["text"])), rules.MAX_EMOJI)
        self.assertLessEqual(len(rules.re.findall(r"(?<!\w)#\w+", draft["text"])), rules.MAX_HASHTAGS)
        self.assertEqual(rules.rule_check(draft["text"], allow_thread=False), [])


class CheckerFallback(T.Env):
    def setUp(self):
        super().setUp()
        self.p3_log = os.path.join(self.tmp, "p3.jsonl")
        srv = fake_provider.serve(0, key="p3-key-0123456789abcdef", models=["p3-model"], name="p3", log=self.p3_log)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers.append(srv)
        self.providers["providers"].append({"name": "p3", "kind": "openai", "baseUrl": "http://127.0.0.1:%d/v1" % srv.server_address[1], "keyEnv": "P3_KEY"})
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump(self.providers, fh)
        os.environ["P3_KEY"] = "p3-key-0123456789abcdef"
        os.environ["PIXIN_PROVIDERS_FILE"] = os.path.join(self.tmp, "providers.json")
        self.set_roles(writer=[("p1", "p1-model"), ("p3", "p3-model")], checker=[("p2", "p2-model")])

    def set_roles(self, writer, checker):
        sel = {
            "primary": {"provider": writer[0][0], "model": writer[0][1]},
            "fallbacks": [{"provider": p, "model": m} for p, m in writer[1:] + checker],
            "roles": {
                "writer": [{"provider": p, "model": m} for p, m in writer],
                "checker": [{"provider": p, "model": m} for p, m in checker],
            },
        }
        with open(os.path.join(self.tmp, "pixin", "models.json"), "w") as fh:
            json.dump({"selection": sel}, fh)

    def fill_budget(self, provider):
        import probe_models
        for _ in range(llm.NIGHT_BUDGET):
            probe_models.ledger_add("night:" + provider)

    def test_checker_falls_back_when_its_provider_night_budget_is_used_up(self):
        self.fill_budget("p2")
        draft = writer.make("daily", "write a tip", "Wiki page: Farming. Water crops daily.")
        self.assertEqual(draft["writer"].split("/")[0], "p1")
        self.assertEqual(draft["checker"].split("/")[0], "p3")
        self.assertNotEqual(draft["writer"].split("/")[0], draft["checker"].split("/")[0])

    def test_checker_falls_back_when_its_provider_returns_429(self):
        # replace p2 with a server that always answers 429
        self.servers[1].shutdown()
        self.servers[1].server_close()
        log = os.path.join(self.tmp, "p2-429.jsonl")
        srv = fake_provider.serve(0, key="p2-key-0123456789abcdef", models=["p2-model"], name="p2", log=log,
                                  rate_limit=("p2-model",), rate_limit_detail="daily quota exceeded")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.servers[1] = srv
        self.providers["providers"][1]["baseUrl"] = "http://127.0.0.1:%d/v1" % srv.server_address[1]
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump(self.providers, fh)
        os.environ["PIXIN_PROVIDERS_FILE"] = os.path.join(self.tmp, "providers.json")
        draft = writer.make("daily", "write a tip", "Wiki page: Farming. Water crops daily.")
        self.assertEqual(draft["checker"].split("/")[0], "p3")
        self.assertNotEqual(draft["writer"].split("/")[0], draft["checker"].split("/")[0])

    def test_the_writer_never_checks_its_own_work_when_every_other_provider_is_out(self):
        self.set_roles(writer=[("p1", "p1-model")], checker=[("p2", "p2-model")])
        self.fill_budget("p2")
        self.fill_budget("p3")
        with self.assertRaises(writer.Dropped) as cm:
            writer.make("daily", "write a tip", "Wiki page: Farming. Water crops daily.")
        self.assertIn("no other provider", str(cm.exception))


class AmaRetry(T.Env):
    DAY = "2026-12-28"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        self.store.add_ama("v4", "Pixels Live Stream AMA", "https://www.youtube.com/watch?v=v4", "2026-12-24 15:00:00", "youtube")
        self.tid = self.store.add_transcript(1, BODY, 1, "test")
        self.eng = self.engine()
        self.eng.prepare(self.DAY)

    def run_step(self):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.eng.step_ama_content(self.DAY)
        return buf.getvalue()

    def test_fact_check_provider_failure_keeps_the_ama_transcript_unused(self):
        real = ama_content.make_thread
        ama_content.make_thread = lambda *a, **k: (_ for _ in ()).throw(
            writer.Dropped("no other provider could fact-check it (cloudflare: night budget used up)"))
        try:
            out = self.run_step()
        finally:
            ama_content.make_thread = real
        self.assertEqual(self.store.transcript(self.tid)["used"], 0, out)
        items = self.store.items_for(self.DAY)
        self.assertTrue(any("try again tomorrow" in (i.get("text") or "").lower() or "retry" in (i.get("payload") or {}).get("reason", "").lower()
                            or "kept" in (i.get("text") or "").lower() for i in items), items)
        self.run_step()
        recap = [i for i in self.store.items_for(self.DAY) if i["slot"] == "ama_recap_1" and i["status"] != "dropped"]
        self.assertEqual(len(recap), 1, self.store.items_for(self.DAY))

    def test_ama_provider_retries_are_capped_and_the_report_says_so(self):
        real = ama_content.make_thread
        ama_content.make_thread = lambda *a, **k: (_ for _ in ()).throw(
            writer.Dropped("no other provider could fact-check it (cloudflare: night budget used up)"))
        try:
            last = ""
            for n in range(1, runner.AMA_PROVIDER_RETRIES + 1):
                day = "2026-12-%02d" % (27 + n)
                self.eng.prepare(day)
                with contextlib.redirect_stdout(io.StringIO()) as buf:
                    self.eng.step_ama_content(day)
                last = buf.getvalue()
                if n < runner.AMA_PROVIDER_RETRIES:
                    self.assertEqual(self.store.transcript(self.tid)["used"], 0, last)
        finally:
            ama_content.make_thread = real
        self.assertEqual(self.store.transcript(self.tid)["used"], 1, last)
        blob = " ".join((i.get("text") or "") + " " + str(i.get("payload") or "") for i in self.store.all("SELECT * FROM items"))
        self.assertTrue("retry" in blob.lower() or "tried" in blob.lower() or "again" in blob.lower(), blob)
        self.assertTrue("no more" in blob.lower() or "stopped" in blob.lower() or "gave up" in blob.lower() or "will not" in blob.lower() or "cap" in blob.lower() or "limit" in blob.lower(), blob)


class NewsRetry(T.Env):
    DAY = "2026-12-28"
    TOPIC = {
        "key": "https://pixelspost.substack.com/p/shop-night::shop",
        "title": "shop",
        "source_title": "Pixels Post",
        "text": "New shop bundles are available this week with limited cosmetics and coin packs. Speed boots cost 450 coins.",
    }

    def test_draft_news_topic_marks_a_dropped_post_used_today(self):
        """Documents the current news-used behaviour the owner asked about: a content drop still consumes the topic."""
        eng = self.engine()
        eng.prepare(self.DAY)
        real = writer.make
        writer.make = lambda *a, **k: (_ for _ in ()).throw(writer.Dropped("tweet 1 is 316 characters (at most 280)"))
        try:
            eng.draft_news_topic(self.DAY, self.TOPIC)
        finally:
            writer.make = real
        self.assertTrue(self.store.seen("news-used", self.TOPIC["key"]))

    def test_news_stays_retryable_when_fact_check_providers_are_unavailable(self):
        eng = self.engine()
        eng.prepare(self.DAY)
        real = writer.make
        writer.make = lambda *a, **k: (_ for _ in ()).throw(
            writer.Dropped("no other provider could fact-check it (cloudflare: night budget used up)"))
        try:
            eng.draft_news_topic(self.DAY, self.TOPIC)
        finally:
            writer.make = real
        self.assertFalse(self.store.seen("news-used", self.TOPIC["key"]))
        writer.make = real
        ids = eng.draft_news_topic(self.DAY, self.TOPIC)
        self.assertTrue(ids)
        self.assertTrue(self.store.seen("news-used", self.TOPIC["key"]))


if __name__ == "__main__":
    unittest.main()
