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
from night import ama_content, approvals, behaviour, giveaways, llm, rules, runner, writer  # noqa: E402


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
        self.assertIn("@pixels_online", kept)
        self.assertTrue(kept.rstrip().endswith("use code: DOJO"), kept)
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


THREAD_EDIT = (
    "AMA recap with the team. The Neon Zone update is live with 12 new quests. @pixels_online\n---\n"
    "Speed boots now cost 450 coins in the shop, and farmers asked about the new festival races.\n---\n"
    "The Farming Festival starts on 20 Nov. All the AMAs: https://www.pixelsdojo.xyz/amas"
)
FB_EDIT = (
    "Friendly check-in from Pixels Dojo. The community hub has several open requests right now, and these are player suggestions, "
    "not plans from the team. Players are sharing what they would like to see, and voting on the ideas they like most. "
    "It is a useful way to see what the community cares about this week. You can see the full list on our page.\n\n"
    "#Pixels #PixelsDojo #Community https://www.pixelsdojo.xyz/community-requests"
)
WIKI_THREAD = (
    "New on the Dojo wiki: how farming works in Pixels. A farm has 12 slots. @pixels_online\n---\n"
    "Speed boots cost 450 coins in the shop.\n---\n"
    "Read the full guide: https://www.pixelsdojo.xyz/pages/draft-1"
)
WINNER_FACTS = (
    "GIVEAWAY RESULT (from the owner, confirmed). Winner: @FarmQueen\nRunner-ups: 2nd @PlotKing, 3rd @SeedSower\n"
    "Prize: a Pixels Land NFT\nRunner-up prizes: 500 coins each for two players"
)
LONG_WINNER = (
    "Congratulations to the monthly giveaway winner and the runner-ups, and thank you to everyone who entered. "
    "The prize is a Pixels Land NFT, and the runner-up prizes are 500 coins each for two players. "
    "The draw was random among everyone who qualified, and we are glad so many farmers joined in this month."
)


class EditAndTags(T.Env):
    DAY = "2026-12-28"

    def test_owner_edit_of_a_thread_wiki_draft_or_facebook_post_keeps_the_content(self):
        orig = llm.complete

        def fake(system, user, **kw):
            if "TASK: EDIT" in user:
                if "Facebook" in user or "#PixelsDojo" in user or "community hub" in user:
                    return {"text": FB_EDIT, "provider": "p1", "model": "p1-model", "same_provider": False}
                if "wiki" in user.lower() or "farming works" in user:
                    return {"text": WIKI_THREAD, "provider": "p1", "model": "p1-model", "same_provider": False}
                return {"text": THREAD_EDIT, "provider": "p1", "model": "p1-model", "same_provider": False}
            return orig(system, user, **kw)

        llm.complete = fake
        try:
            thread = writer.edit(THREAD_EDIT, "keep every tweet")
            wiki = writer.edit(WIKI_THREAD, "keep every tweet")
            fb = writer.edit(FB_EDIT, "keep the facebook post")
        finally:
            llm.complete = orig
        self.assertIn("\n---\n", thread["text"], thread["text"])
        self.assertGreater(len(rules.split_thread(thread["text"])), 1)
        self.assertIn("Farming Festival", thread["text"])
        self.assertIn("https://www.pixelsdojo.xyz/amas", thread["text"])
        self.assertIn("\n---\n", wiki["text"], wiki["text"])
        self.assertIn("12 slots", wiki["text"])
        self.assertGreater(len(fb["text"]), 280, fb["text"])
        self.assertIn("#PixelsDojo", fb["text"])
        self.assertIn("community hub", fb["text"])

        self.store.put("list_day", self.DAY)
        iid = self.store.add_item(self.DAY, "ama_recap_1", "wiki_article", "X", "AMA recap", THREAD_EDIT)
        self.store.number_items(self.DAY)
        llm.complete = fake
        try:
            reply = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY).handle("edit 1: keep every tweet")
        finally:
            llm.complete = orig
        saved = self.store.item(iid)["text"]
        self.assertIn("Number 1 is rewritten", reply)
        self.assertIn("\n---\n", saved, saved)
        self.assertIn("Farming Festival", saved)

    def test_a_trimmed_giveaway_winner_post_keeps_the_winner_handles(self):
        spec = giveaways.winner_spec({"date": "2026-12-12", "prize": "a Pixels Land NFT", "runner_prizes": "500 coins each"},
                                     [(1, "FarmQueen"), (2, "PlotKing"), (3, "SeedSower")])
        kept = rules.normalize(LONG_WINNER, tags=tuple(spec["tags"]), allow_thread=False, allow_link=False)
        self.assertLessEqual(rules.tweet_len(kept), 280, kept)
        for handle in spec["tags"] + ["@pixels_online"]:
            self.assertIn(handle, kept, kept)
        self.assertIn("@pixels_online", kept)
        self.assertTrue(kept.rstrip().endswith("use code: DOJO"), kept)

        writes = []
        orig = llm.complete

        def fake(system, user, **kw):
            if "TASK: CHECK" in user:
                return {"text": '{"ok": true, "problems": []}', "provider": "p2", "model": "p2-model", "same_provider": False}
            writes.append(user)
            return {"text": LONG_WINNER, "provider": "p1", "model": "p1-model", "same_provider": False}

        llm.complete = fake
        try:
            draft = writer.make("giveaway_winner", spec["instruction"], WINNER_FACTS, audience="any", tags=tuple(spec["tags"]), allow_link=False)
        finally:
            llm.complete = orig
        for handle in spec["tags"] + ["@pixels_online"]:
            self.assertIn(handle, draft["text"], draft["text"])
        self.assertLessEqual(rules.tweet_len(draft["text"]), 280)

    def test_make_uses_the_same_allow_thread_decision_for_the_prompt_and_the_trim(self):
        seen = []
        orig = llm.complete

        def fake(system, user, **kw):
            seen.append(system + "\n" + user)
            if "TASK: CHECK" in user:
                return {"text": '{"ok": true, "problems": []}', "provider": "p2", "model": "p2-model", "same_provider": False}
            if "one short tweet" in (system + user).lower() or "do not write a thread" in (system + user).lower():
                return {"text": "gm water crops daily @pixels_online", "provider": "p1", "model": "p1-model", "same_provider": False}
            return {"text": "AMA recap hook. @pixels_online\n---\nSecond tweet with the confirmed news.", "provider": "p1", "model": "p1-model", "same_provider": False}

        llm.complete = fake
        try:
            writer.make("news", "Write a recap.", "Water crops daily. Confirmed news.", audience="any", allow_thread=True, allow_link=False)
            news_forced_thread = seen[-2] + seen[-1] if len(seen) >= 2 else "\n".join(seen)
            seen.clear()
            writer.make("ama_thread", "Write a short note.", "Water crops daily.", audience="any", allow_thread=False, allow_link=False)
            ama_forced_single = "\n".join(seen)
            seen.clear()
            writer.make("news", "Write a recap.", "Confirmed news.", audience="any", tweets=(2, 4), allow_link=False)
            tweets_forced = "\n".join(seen)
        finally:
            llm.complete = orig
        self.assertIn("---", news_forced_thread)
        self.assertNotIn("Do not write a thread", news_forced_thread)
        self.assertIn("one short tweet", ama_forced_single.lower())
        self.assertIn("Do not write a thread", ama_forced_single)
        self.assertIn("---", tweets_forced)
        self.assertNotIn("Do not write a thread", tweets_forced)


if __name__ == "__main__":
    unittest.main()
