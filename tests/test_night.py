"""P3a-1: the night engine: tracker, calendar, xflux (hard cap), rules, writer + checker on different models, facts, approvals, Telegram, scheduler."""
import contextlib
import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "pixin"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import door_client  # noqa: E402
import fake_door  # noqa: E402
import fake_provider  # noqa: E402
import night_fakes as nf  # noqa: E402
import probe_models  # noqa: E402
import voice_check  # noqa: E402
from night import approvals, calendar, facts as facts_mod, llm, ready, rules, runner, sources, store as store_mod, telegram, voice, writer, xflux  # noqa: E402

SAST = calendar.SAST


def at(day, h, m=0):
    """An aware time on the given SAST day."""
    y, mo, d = (int(x) for x in day.split("-"))
    return datetime.datetime(y, mo, d, h, m, tzinfo=SAST)


class Env(unittest.TestCase):
    """Two fake model providers (so the checker can be a DIFFERENT provider), a models.json chain, a tracker in a temp folder, fake door/xflux/feed/Telegram."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old_env = dict(os.environ)
        llm._slow.clear()                                                        # no provider carries a "timed out" mark from another test
        os.environ["PIXIN_LOG_DIR"] = os.path.join(self.tmp, "logs")              # the tests never write Pixin's log files or heartbeat to the real volume
        os.environ["PIXIN_DATA_DIR"] = os.path.join(self.tmp, "pixin")
        os.environ["PIXIN_YOUTUBE_BASE"] = "http://127.0.0.1:1"                  # the tests never fetch a stream's page from the real YouTube (a refused connection = "no date from the page")
        self.saved = (voice_check.DATA_DIR, probe_models.DATA_DIR, writer.VOICE_FILE, runner.WORKSPACE, voice_check.PACE_GAP)
        data = os.path.join(self.tmp, "pixin")
        os.makedirs(data)
        voice_check.DATA_DIR = probe_models.DATA_DIR = data
        writer.VOICE_FILE = os.path.join(data, "voice-guide.md")
        runner.WORKSPACE = os.path.join(self.tmp, "queue")
        self.saved_ready, ready.FILE = ready.FILE, os.path.join(self.tmp, "Ready to post.md")
        self.servers = []
        self.logs = {}
        for name in ("p1", "p2"):
            self.logs[name] = os.path.join(self.tmp, name + ".jsonl")
            srv = fake_provider.serve(0, key=name + "-key-0123456789abcdef", models=[name + "-model"], name=name, log=self.logs[name])
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.servers.append(srv)
        self.providers = {"providers": [{"name": n, "kind": "openai", "baseUrl": "http://127.0.0.1:%d/v1" % s.server_address[1], "keyEnv": n.upper() + "_KEY"}
                                         for n, s in zip(("p1", "p2"), self.servers)]}
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump(self.providers, fh)
        os.environ["PIXIN_PROVIDERS_FILE"] = os.path.join(self.tmp, "providers.json")
        os.environ["P1_KEY"], os.environ["P2_KEY"] = "p1-key-0123456789abcdef", "p2-key-0123456789abcdef"
        self.set_chain([("p1", "p1-model"), ("p2", "p2-model")])
        self.store = store_mod.Store(os.path.join(self.tmp, "tracker.db"))
        self.door_srv, self.door_state, self.door_url = fake_door.make()
        self.door = door_client.DoorClient(self.door_url, fake_door.TOKEN)
        self.xsrv = nf.fake_xflux()
        self.feedsrv = nf.fake_feed()
        os.environ["PIXIN_YT_FEED_URL"] = self.feedsrv["url"].rstrip("/") + "/yt"   # AMA detection never hits the real YouTube feed
        self.tg = nf.fake_telegram()
        os.environ["PIXIN_TELEGRAM_API"] = self.tg["url"]
        telegram.API = self.tg["url"]
        xflux.BASE = self.xsrv["url"]

    def tearDown(self):
        for s in self.servers + [self.door_srv, self.xsrv["srv"], self.feedsrv["srv"], self.tg["srv"]]:
            s.shutdown()
            s.server_close()
        voice_check.DATA_DIR, probe_models.DATA_DIR, writer.VOICE_FILE, runner.WORKSPACE, voice_check.PACE_GAP = self.saved
        ready.FILE = self.saved_ready
        os.environ.clear()
        os.environ.update(self.old_env)
        os.environ.pop("PIXIN_NIGHT_NOW", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_chain(self, chain):
        sel = {"primary": {"provider": chain[0][0], "model": chain[0][1]}, "fallbacks": [{"provider": p, "model": m} for p, m in chain[1:]]}
        with open(os.path.join(self.tmp, "pixin", "models.json"), "w") as fh:
            json.dump({"selection": sel}, fh)

    def bot(self):
        return telegram.Bot(nf.TG_TOKEN, nf.TG_CHAT)

    def xf(self, day="2026-11-16", key=nf.XFLUX_KEY):
        return xflux.Xflux(self.store, key=key, day=day, sleep=lambda s: None)

    def feed(self):
        return lambda: sources.pixels_post(self.feedsrv["url"])

    def engine(self, bot=True, xf=True, door=True):
        return runner.Engine(self.store, self.door if door else None, self.xf() if xf else None, self.bot() if bot else None, feed_fn=self.feed())

    def calls(self, name):
        try:
            with open(self.logs[name]) as fh:
                return [json.loads(l) for l in fh.read().splitlines()]
        except OSError:
            return []


class StoreTests(Env):
    def test_topic_keys_ignore_order_case_and_small_words(self):
        self.assertEqual(store_mod.topic_key("The NEW Backpack!"), store_mod.topic_key("backpack new"))
        self.assertTrue(store_mod.similar(store_mod.topic_key("AMA recap 11 Nov 2026"), store_mod.topic_key("11 Nov 2026 AMA recap thread")))
        self.assertFalse(store_mod.similar(store_mod.topic_key("Honey article"), store_mod.topic_key("Guilds article")))

    def test_the_seed_holds_the_specs_ledger_entry_and_backlog_and_is_idempotent(self):
        self.assertTrue(self.store.seed())
        self.assertFalse(self.store.seed())
        led = self.store.covered("AMA recap 11 Nov 2026")
        self.assertEqual(led["link"], "https://www.pixelsdojo.xyz/pages/ama-recap-11-nov-2026")
        self.assertEqual((led["date"], led["platform"]), ("2026-11-15", "wiki + X thread"))
        texts = [i["text"].lower() for i in self.store.ideas(uncovered_only=False)]
        for want in ("the new hud", "the new backpack", "the new player controls", "the neon zone update", "honey wiki article", "guilds wiki article",
                     "chapters wiki article", "premium membership wiki article", "current community board requests"):
            self.assertTrue(any(want in t for t in texts), want)
        self.assertEqual(sum(1 for t in texts if "2 missing amas" in t), 2)
        self.assertTrue(any("19 wiki pages" in t for t in texts) and any("9 thin" in t for t in texts) and any("staked" in t and "stacked" in t for t in texts))
        needs = {i["text"]: i["needs"] for i in self.store.ideas(uncovered_only=False)}
        self.assertEqual(needs["The new HUD"], "screenshots")                       # only Lizzy plays: game-update items need her screenshots
        self.assertEqual(needs["Guilds wiki article"], "lizzy_input")
        self.assertIsNone(needs["Honey wiki article"])
        self.assertEqual(len(self.store.ideas(needs_ok=True)), 1)                    # Honey is the only idea that needs nothing from her
        covered = [i for i in self.store.ideas(uncovered_only=False) if i["covered"]]
        self.assertEqual([i["text"] for i in covered], ["AMA recap 11 Nov 2026"])

    def test_no_repeats(self):
        self.store.seed()
        self.assertIsNotNone(self.store.covered("ama recap 11 nov 2026"))
        self.assertIsNone(self.store.covered("AMA recap 18 Nov 2026"))

    def test_the_counter_cap_is_hard_even_under_threads(self):
        results = []

        def grab():
            results.append(self.store.take("2026-11-16", "xflux", 25))
        threads = [threading.Thread(target=grab) for _ in range(40)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(1 for ok, _ in results if ok), 25)
        self.assertEqual(self.store.used("2026-11-16", "xflux"), 25)
        self.assertEqual(self.store.take("2026-11-17", "xflux", 25), (True, 1))      # a new day starts again

    def test_steps_are_recorded_so_a_restart_resumes(self):
        self.assertFalse(self.store.step_done("2026-11-16", "news"))
        self.store.step("2026-11-16", "news", "done")
        self.assertTrue(self.store.step_done("2026-11-16", "news"))
        self.store.step("2026-11-16", "slots", "failed", "boom")
        self.assertFalse(self.store.step_done("2026-11-16", "slots"))


class CalendarTests(Env):
    def test_every_weekday_has_the_daily_post_and_exactly_the_confirmed_themed_slot(self):
        want = ["companion_promo", "wiki_article_1", "creator_spotlight", "nft_promo", "wiki_article_2", "hints_or_board", "week_ahead"]
        for i, themed in enumerate(want):
            day = (datetime.date(2026, 11, 16) + datetime.timedelta(days=i)).isoformat()      # 16 Nov 2026 is a Monday
            slots = calendar.slots_for(day)
            self.assertEqual([s["slot"] for s in slots], ["daily", themed], day)
            self.assertEqual(slots[0]["weekday"], calendar.DAYS[i])
        # the weekly Beginner tip: every other Saturday it takes the place of the hints / board round-up (ISO weeks 48, 50 ...); the other Saturdays keep the round-up
        self.assertEqual([s["slot"] for s in calendar.slots_for("2026-11-21")], ["daily", "hints_or_board"])             # ISO week 47
        self.assertEqual([s["slot"] for s in calendar.slots_for("2026-11-28")], ["daily", "beginner_tip"])              # ISO week 48
        self.assertEqual([s["slot"] for s in calendar.slots_for("2026-12-05")], ["daily", "community_roundup"])          # the first community requests round-up (P3a-2)
        self.assertEqual([s["slot"] for s in calendar.slots_for("2026-12-12")], ["daily", "beginner_tip"])
        self.assertNotIn("beginner_tip", [s["slot"] for d in range(16, 22) for s in calendar.slots_for("2026-11-%d" % d)])   # never on another day
        old = calendar.BEGINNER_EVERY_WEEKS
        calendar.BEGINNER_EVERY_WEEKS = 1
        try:
            self.assertEqual([s["slot"] for s in calendar.slots_for("2026-11-21")], ["daily", "beginner_tip"])           # PIXIN_BEGINNER_TIP_EVERY_WEEKS=1: every Saturday
        finally:
            calendar.BEGINNER_EVERY_WEEKS = old
        self.assertEqual(calendar.slots_for("2026-11-16")[1]["link"], "https://www.pixelsdojo.xyz/companion")
        self.assertEqual(calendar.slots_for("2026-11-19")[1]["link"], "https://www.pixelsdojo.xyz/merch")

    def test_the_clock_is_sast(self):
        utc = datetime.datetime(2026, 11, 15, 23, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(calendar.day_str(calendar.now_sast(utc)), "2026-11-16")
        self.assertEqual(calendar.now_sast(utc).hour, 1)                                  # 23:00 UTC is 01:00 SAST, when the night starts


class XfluxTests(Env):
    def test_reads_the_user_and_the_timeline_with_a_bearer_key_and_only_ever_gets(self):
        xf = self.xf()
        self.assertEqual(xf.user("pixelsdojo")["data"]["username"], "pixelsdojo")
        self.assertEqual(xf.user("pixelsdojo")["data"]["id"], "4242")                    # an id is a STRING
        tweets, cur, _ = xf.timeline("pixelsdojo")                                       # BY HANDLE, as xflux's docs say
        self.assertEqual((len(tweets), cur), (6, "p2"))
        t2, cur2, _ = xf.timeline("@pixelsdojo", cur)
        self.assertEqual((len(t2), cur2), (6, None))
        self.assertEqual(self.xsrv["calls"][2:], ["/api/v1/users/pixelsdojo/tweets?limit=20", "/api/v1/users/pixelsdojo/tweets?limit=20&cursor=p2"])
        with self.assertRaises(xflux.XfluxError) as cm:                                  # the OLD call (a numeric id in the path) is what the live API refused with 502
            xf.timeline("4242")
        self.assertEqual(cm.exception.status, 502)
        self.assertTrue(all(a == "Bearer " + nf.XFLUX_KEY for a in self.xsrv["auth"]))
        self.assertEqual(set(self.xsrv["methods"]), {"GET"})
        self.assertTrue(self.xsrv["calls"][0].startswith("/api/v1/users/pixelsdojo"))
        self.assertEqual(xf.used_today(), 5)

    def test_search_uses_the_search_path_with_a_limit_and_the_old_path_is_gone(self):
        xf = self.xf()
        tweets, _, _ = xf.search("from:pixels_online", limit=5)
        self.assertEqual(len(tweets), 1)
        self.assertEqual(self.xsrv["calls"][0], "/api/v1/search?q=from%3Apixels_online&limit=5")
        self.assertFalse(any("/tweets/search" in c for c in self.xsrv["calls"]))
        os.environ["XFLUX_PATH_SEARCH"] = "/tweets/search"                              # a stale Railway override would bring the 502 back: the job warns about it
        with self.assertRaises(xflux.XfluxError) as cm:
            self.xf().search("from:pixels_online")
        self.assertEqual(cm.exception.status, 502)

    def test_hard_cap_of_25_a_day_stops_the_26th_call_before_it_is_made(self):
        xf = self.xf()
        for _ in range(25):
            xf.user("pixelsdojo")
        n = len(self.xsrv["calls"])
        with self.assertRaises(xflux.XfluxError) as cm:
            xf.user("pixelsdojo")
        self.assertEqual(cm.exception.kind, "cap")
        self.assertEqual(len(self.xsrv["calls"]), n)                                       # no 26th request reached xflux
        self.assertEqual(xf.remaining(), 0)

    def test_failed_calls_count_too_and_a_wrong_key_never_shows_in_an_error(self):
        xf = self.xf(key="xflux_WRONG_key_abcdefgh")
        with self.assertRaises(xflux.XfluxError) as cm:
            xf.user("pixelsdojo")
        self.assertEqual(cm.exception.status, 401)
        self.assertNotIn("xflux_WRONG_key_abcdefgh", str(cm.exception))
        self.assertEqual(xf.used_today(), 1)
        self.xsrv["fail"] = 500
        with self.assertRaises(xflux.XfluxError):
            self.xf().user("pixelsdojo")
        self.assertEqual(self.store.used("2026-11-16", "xflux"), 2)

    def test_no_key_means_no_call_and_no_count(self):
        xf = self.xf(key="")
        with self.assertRaises(xflux.XfluxError) as cm:
            xf.user("pixelsdojo")
        self.assertEqual(cm.exception.kind, "no_key")
        self.assertEqual((self.xsrv["calls"], xf.used_today()), ([], 0))

    def test_tweet_parser_accepts_other_shapes_and_paths_are_settings(self):
        got = xflux.extract_tweets({"result": {"items": [{"tweet_id": 5, "full_text": "hello", "user": {"screen_name": "a"}}]}, "pagination": {"next": "c2"}})
        self.assertEqual((got[0]["id"], got[0]["url"]), ("5", "https://twitter.com/a/status/5"))
        self.assertEqual(xflux.next_cursor({"pagination": {"next": "c2"}}), "c2")
        os.environ["XFLUX_PATH_TIMELINE"] = "/users/{username}/tweets"
        self.assertEqual(len(self.xf().timeline("pixelsdojo")[0]), 6)


class SourcesRulesTests(Env):
    def test_the_pixels_post_feed_is_parsed_and_events_and_amas_are_recognised(self):
        items = sources.pixels_post(self.feedsrv["url"])
        self.assertEqual(len(items), 2)
        self.assertIn("new area with new quests", items[0]["text"])
        self.assertTrue(sources.is_event(items[1]) and not sources.is_event({"title": "A farming tip"}))
        self.assertTrue(sources.is_ama({"title": "AMA recap 11 Nov"}))

    def test_the_rule_checks_catch_each_content_rule(self):
        ok = "gm water crops daily 🐰 @pixels_online https://www.pixelsdojo.xyz/pages/farming"
        self.assertEqual(rules.rule_check(ok), [])
        bad = {"x.com link": "@pixels_online see https://x.com/a/status/1", "off-site": "@pixels_online see https://example.com/a", "no tag": "gm water crops",
               "hype": "@pixels_online Don't miss out on this", "money": "@pixels_online PIXEL will pump, buy now", "3 hashtags": "@pixels_online #a #b #c",
               "rumour": "@pixels_online a leak says new land", "too long": "@pixels_online " + "x" * 300}
        for name, text in bad.items():
            self.assertTrue(rules.rule_check(text), name)
        self.assertEqual(rules.rule_check("a leak (unconfirmed) says new land @pixels_online"), [])        # labelled rumours may pass
        self.assertTrue(any("x.com" in p for p in rules.rule_check(bad["x.com link"])))
        self.assertEqual(rules.rule_check("see @pixels_online https://twitter.com/a/status/1"), [])
        self.assertTrue(rules.human_flags("here is how to dupe items"))
        self.assertEqual(rules.human_flags("water your crops"), [])

    def test_a_thread_keeps_its_link_for_the_last_tweet_and_links_count_23_characters(self):
        thread = "one @pixels_online\n---\ntwo\n---\nthree https://www.pixelsdojo.xyz/pages/a"
        self.assertEqual(rules.rule_check(thread), [])
        self.assertTrue(any("only in the last tweet" in p for p in rules.rule_check("one @pixels_online https://www.pixelsdojo.xyz/pages/a\n---\ntwo")))
        self.assertEqual(rules.tweet_len("a https://www.pixelsdojo.xyz/pages/a-very-long-address-that-goes-on-and-on-and-on-and-on-forever-and-ever"), 2 + 23)
        self.assertEqual(rules.clean('"Tweet: gm"'), "gm")


class LlmWriterTests(Env):
    def test_the_chain_is_used_from_the_top_and_the_checker_goes_to_a_different_provider(self):
        res = llm.complete("sys", "TASK: WRITE\nSLOT: daily\nFACTS")
        self.assertEqual(res["provider"], "p1")
        res2 = llm.complete("sys", "TASK: CHECK", avoid="p1")
        self.assertEqual((res2["provider"], res2["same_provider"]), ("p2", False))
        self.set_chain([("p1", "p1-model")])
        res3 = llm.complete("sys", "TASK: CHECK", avoid="p1")
        self.assertEqual((res3["provider"], res3["same_provider"]), ("p1", True))      # nothing else: the same provider, and it says so

    def test_writer_and_checker_run_on_different_providers_and_the_draft_passes(self):
        d = writer.make("daily", "write a tip", "Wiki page: Farming. Water crops daily.")
        self.assertEqual(d["flags"], [])
        self.assertTrue(d["writer"].startswith("p1/") and d["checker"].startswith("p2/"))
        self.assertIn("@pixels_online", d["text"])
        self.assertEqual(rules.rule_check(d["text"]), [])

    def test_a_bad_first_draft_is_rewritten_once_with_the_problems_listed(self):
        d = writer.make("daily", "write a tip", "FORCE-BAD facts about farming")
        self.assertEqual(rules.rule_check(d["text"]), [])
        prompts = [c["last_user"] for c in self.calls("p1")]
        self.assertTrue(any("FIX THESE PROBLEMS" in p for p in prompts))
        self.assertEqual(d["flags"], [])

    def test_a_draft_the_checker_keeps_failing_is_rewritten_twice_then_dropped_with_the_reason(self):
        with self.assertRaises(writer.Dropped) as cm:
            writer.make("daily", "write a tip", "PRICEWILLPUMP facts")
        self.assertIn("price", str(cm.exception))
        prompts = [c["last_user"] for c in self.calls("p1")]
        self.assertEqual(len([p for p in prompts if "FIX THESE PROBLEMS" in p]), 2)               # two automatic rewrites, no more

    def test_an_unreadable_checker_answer_is_never_treated_as_ok(self):
        with self.assertRaises(writer.Dropped) as cm:
            writer.make("daily", "write a tip", "UNREADABLE facts")
        self.assertIn("could not be read", str(cm.exception))

    def test_with_no_second_provider_nothing_is_posted_unchecked(self):
        self.set_chain([("p1", "p1-model")])
        with self.assertRaises(writer.Dropped) as cm:
            writer.make("daily", "write a tip", "Water crops daily.")
        self.assertIn("no other provider", str(cm.exception))

    def test_the_checker_is_always_a_different_provider_and_sees_all_the_facts(self):
        d = writer.make("daily", "write a tip", "Water crops daily. " + "x" * 3400 + " END-OF-FACTS")
        self.assertEqual(d["writer"].split("/")[0], "p1")
        self.assertEqual(d["checker"].split("/")[0], "p2")
        seen = []
        orig = llm.complete
        llm.complete = lambda system, user, **kw: (seen.append((user, kw)), orig(system, user, **kw))[1]
        try:
            writer.ai_check("gm", "Water crops. " + "x" * 3400 + " END-OF-FACTS", "p1")
        finally:
            llm.complete = orig
        self.assertTrue("END-OF-FACTS" in seen[0][0] and "strict fact-checker" in seen[0][0])        # the checker sees more than the writer's 3500 characters
        self.assertTrue(seen[0][1]["strict"] and seen[0][1]["avoid"] == "p1")

    def test_a_number_that_is_not_in_the_facts_fails_the_code_check(self):
        self.assertEqual(rules.unsupported_facts("gm 12 new quests on the 15th @pixels_online", "12 new quests start 15 Dec"), [])
        self.assertIn("the number 13 is not in the facts", rules.unsupported_facts("13 new quests", "12 new quests"))
        self.assertEqual(rules.unsupported_facts("1,000 PIXEL", "reward 1000 PIXEL"), [])
        self.assertTrue(rules.unsupported_facts("ask @someone", "no handles"))

    def test_the_mechanical_fixes_are_done_in_code(self):
        # starts with @, link inside, Substack link: tag at the END of tweet 1, ONE link, news page instead of Substack
        n = rules.normalize("@pixels_online Season news from the Pixels Post. Read https://pixelspost.substack.com/p/abc now")
        self.assertEqual(rules.rule_check(n), [])
        self.assertTrue(n.startswith("Season news") and "@pixels_online https://www.pixelsdojo.xyz/news" in n and "substack" not in n)
        # a long post becomes a thread; the link only in the last tweet; every tweet within 280
        long = "@pixels_online " + " ".join("Sentence number %d tells you one more thing about farming." % i for i in range(12)) + " https://www.pixelsdojo.xyz/pages/a"
        t = rules.normalize(long)
        tweets = rules.split_thread(t)
        self.assertGreater(len(tweets), 1)
        self.assertTrue(all(rules.tweet_len(x) <= 280 for x in tweets))
        self.assertTrue(tweets[0].endswith("@pixels_online") and not tweets[0].startswith("@"))
        self.assertEqual([("https://" in x) for x in tweets], [False] * (len(tweets) - 1) + [True])
        self.assertEqual(rules.rule_check(t), [])
        # two links: one is kept
        self.assertEqual(len(rules.URL_RE.findall(rules.normalize("gm https://www.pixelsdojo.xyz/a and https://www.pixelsdojo.xyz/b"))), 1)
        self.assertTrue(any("starts with @" in p for p in rules.rule_check("@farmqueen nice @pixels_online")))

    def test_the_approved_voice_guide_is_used_when_it_exists(self):
        self.assertNotIn("Voice guide approved", writer.system_prompt())
        with open(writer.VOICE_FILE, "w") as fh:
            fh.write("Open with gm. Link last.")
        self.assertIn("Voice guide approved by the owner", writer.system_prompt())
        self.assertIn("Open with gm. Link last.", writer.system_prompt())
        self.assertIn("bunny ninja", writer.system_prompt())

    def test_the_night_budget_is_per_provider_and_the_chain_moves_on(self):
        llm.NIGHT_BUDGET = 1
        try:
            llm.complete("s", "TASK: WRITE\nSLOT: a")
            res = llm.complete("s", "TASK: WRITE\nSLOT: b")                              # p1's night budget (1) is spent: p2 answers
            self.assertEqual(res["provider"], "p2")
        finally:
            llm.NIGHT_BUDGET = 30

    def test_no_chain_is_a_clear_error_not_a_crash(self):
        os.remove(os.path.join(self.tmp, "pixin", "models.json"))
        with self.assertRaises(llm.LLMUnavailable):
            llm.complete("s", "u")


class FirstNightFixesTests(Env):
    """The four problems of the first real night."""
    DAY = "2026-11-16"

    def test_the_night_writer_fills_the_cloudflare_account_id_like_the_probe_does(self):
        provs = {"providers": [{"name": "cf", "kind": "openai", "baseUrl": "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1",
                                "keyEnv": "CF_KEY", "extraEnv": ["CLOUDFLARE_ACCOUNT_ID"]}]}
        path = os.path.join(self.tmp, "cf.json")
        with open(path, "w") as fh:
            json.dump(provs, fh)
        os.environ.update(PIXIN_PROVIDERS_FILE=path, CF_KEY="cfkey")
        os.environ.pop("CLOUDFLARE_ACCOUNT_ID", None)
        self.assertEqual(voice_check.provider_info("cf")["missingEnv"], ["CLOUDFLARE_ACCOUNT_ID"])
        os.environ["CLOUDFLARE_ACCOUNT_ID"] = "abc123"
        self.assertEqual(voice_check.provider_info("cf")["base"], "https://api.cloudflare.com/client/v4/accounts/abc123/ai/v1")

    def test_an_empty_answer_is_asked_again_with_room_and_the_reason_is_logged(self):
        # a model that thinks first: no text while max_tokens is small or a system message is present
        import http.server
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((body["max_tokens"], [m["role"] for m in body["messages"]], self.headers.get("User-Agent")))
                ok = body["max_tokens"] >= 1500 and len(body["messages"]) == 1
                msg = {"content": "the answer"} if ok else {"content": None, "reasoning_content": "hmm..."}
                raw = json.dumps({"choices": [{"message": msg, "finish_reason": "stop" if ok else "length"}]}).encode()
                self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.providers["providers"][0]["baseUrl"] = "http://127.0.0.1:%d/v1" % srv.server_address[1]
        with open(os.path.join(self.tmp, "providers.json"), "w") as fh:
            json.dump(self.providers, fh)
        logs = []
        res = llm.complete("sys", "user", max_tokens=300, log=logs.append)
        self.assertEqual((res["provider"], res["text"]), ("p1", "the answer"))
        self.assertEqual([x[0] for x in seen], [300, 1500])
        self.assertEqual(seen[1][1], ["user"])
        self.assertEqual(seen[0][2], "node")

    def test_every_failure_reason_is_logged_with_the_provider_and_model(self):
        self.set_chain([("p1", "p1-model"), ("p2", "p2-model")])
        os.environ["P1_KEY"] = "wrong-key"
        logs = []
        res = llm.complete("sys", "user", log=logs.append)
        self.assertEqual(res["provider"], "p2")
        self.assertTrue(any("p1/p1-model: HTTP 401" in l for l in logs), logs)

    def test_the_voice_study_reads_the_account_by_handle_and_remembers_the_route(self):
        xf = self.xf()
        logs = []
        posts, n, problem = voice.study(xf, log=logs.append)
        self.assertGreaterEqual(len(posts), 10)
        self.assertEqual(self.xsrv["calls"][:2], ["/api/v1/users/pixelsdojo/tweets?limit=20", "/api/v1/users/pixelsdojo/tweets?limit=20&cursor=p2"])      # by handle: no user lookup, no id
        self.assertEqual((self.store.get("voice_route"), self.store.get("x_uid:pixelsdojo")), ("handle", None))
        self.assertTrue(any("route 'handle' returned" in l for l in logs), logs)
        before = len(self.xsrv["calls"])
        self.store.put("voice_route", "id")                                                                       # an old remembered route is read as 'handle'
        voice.study(self.xf(), log=logs.append)
        self.assertEqual(self.xsrv["calls"][before], "/api/v1/users/pixelsdojo/tweets?limit=20")

    def test_the_voice_study_falls_back_to_the_search_and_spends_at_most_three_calls_finding_a_route(self):
        xf = self.xf()
        xf.timeline = lambda key, cursor=None: ([], None, {"weird": {"items": [{"a": 1}]}})
        logs = []
        posts, n, problem = voice.study(xf, log=logs.append)
        self.assertEqual(n, 2)                                                                                    # the handle timeline + ONE search
        self.assertTrue(any("structure:" in l and "weird" in l for l in logs), logs)
        self.assertTrue(any("from%3Apixelsdojo" in c for c in self.xsrv["calls"]))
        self.assertIn("no posts", problem)

    def test_pasted_voice_examples_write_the_guide_when_xflux_has_no_posts(self):
        eng = self.engine()
        eng.xf.timeline = lambda key, cursor=None: ([], None, {})
        eng.xf.search = lambda q, cursor=None: ([], None, {})
        alerts = []
        eng.alert = alerts.append
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_voice_guide(self.DAY)
            eng.step_voice_guide(self.DAY)                                                                        # asks ONCE, not every night
        self.assertEqual(len([a for a in alerts if "voice:" in a]), 1)
        self.assertEqual(self.store.get("voice_xflux_empty"), "yes")
        ap = approvals.Approvals(self.store, day_fn=lambda: self.DAY)
        for i in range(5):
            reply = ap.handle("voice: gm farmers %d water your crops @pixels_online" % i)
        self.assertIn("Saved example 5", reply)
        calls = len(self.xsrv["calls"])
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_voice_guide(self.DAY)
        self.assertEqual(len(self.xsrv["calls"]), calls)                                                          # no xflux calls once it is known to be empty
        guide = [i for i in self.store.items_for(self.DAY) if i["kind"] == "voice_guide"]
        self.assertEqual(len(guide), 1)
        self.assertTrue(any("pasted by the owner" in f for f in guide[0]["flags"]))

    def test_a_dropped_item_is_one_line_in_the_list_and_never_approvable_or_ready(self):
        eng = self.engine()
        with contextlib.redirect_stdout(io.StringIO()):
            eng.drop(self.DAY, "daily", "tip farming", "the number 13 is not in the facts")
        items = self.store.number_items(self.DAY)
        self.assertEqual(items, [])
        text = approvals.render_list(self.store, self.DAY)
        self.assertNotIn("the number 13", text)                                                                     # no raw reason in the daily list
        self.assertNotIn("not in the facts", text)
        self.assertIn("I skipped 1 idea", text)
        self.assertIn("the number 13 is not in the facts", approvals.Approvals(self.store, day_fn=lambda: self.DAY).handle("show dropped"))
        self.assertEqual(self.store.approved_posts(), [])
        self.assertTrue(self.store.one("SELECT id FROM items WHERE day = ? AND slot = 'daily'", (self.DAY,)))      # the slot is not redone
        ap = approvals.Approvals(self.store, day_fn=lambda: self.DAY)
        self.assertIn("not on today's list", ap.handle("yes 1"))
        self.assertNotIn("approved", ap.handle("yes all"))

    def test_a_502_from_xflux_is_retried_once_later_in_the_night_and_logged_clearly(self):
        eng = self.engine()
        self.xsrv["fail"] = 502
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            eng.step_x_research(self.DAY)
            self.assertEqual(self.store.get("x_retry:" + self.DAY), "yes")
            eng.step_x_research_retry(self.DAY)                                                  # still down: one retry, then no more
            eng.step_x_research_retry(self.DAY)
        out = buf.getvalue()
        self.assertIn("on THEIR side", out)
        self.assertIn("RETRY FAILED too", out)
        lookups = [c for c in self.xsrv["calls"] if c.startswith("/api/v1/users/pixels_online")]
        self.assertEqual(len(lookups), 2)                                                        # the night and ONE retry
        self.assertLessEqual(self.store.used(self.DAY, "xflux"), 4)                              # (a search fallback only after the retry, once)

    def test_a_4xx_from_xflux_is_not_retried(self):
        eng = self.engine()
        self.xsrv["fail"] = 401
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_x_research(self.DAY)
            eng.step_x_research_retry(self.DAY)
        self.assertEqual(len([c for c in self.xsrv["calls"] if c.startswith("/api/v1/users/pixels_online")]), 1)

    def test_the_retry_step_does_nothing_when_the_first_read_worked(self):
        eng = self.engine()
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_x_research(self.DAY)
            n = len(self.xsrv["calls"])
            eng.step_x_research_retry(self.DAY)
        self.assertEqual(len(self.xsrv["calls"]), n)

    def test_the_official_news_comes_from_the_timeline_not_from_search(self):
        eng = self.engine()
        eng.prepare(self.DAY)
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_x_research(self.DAY)
        self.assertEqual([c for c in self.xsrv["calls"] if "/tweets/search" in c], [])
        self.assertTrue(any(f["key"] == "x:9101" for f in eng.feed))

    def test_search_is_only_a_fallback_and_not_tried_again_for_three_days_after_it_failed(self):
        eng = self.engine()
        eng.xf.timeline = lambda key, cursor=None: ([], None, {})                                # the timeline works but is empty
        self.xsrv["fail"] = 0
        orig = eng.xf.search
        eng.xf.search = lambda q, cursor=None: (_ for _ in ()).throw(xflux.XfluxError("xflux answered HTTP 502", "http", 502))
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            eng.step_x_research(self.DAY)
        self.assertIn("search fallback failed", buf.getvalue())
        self.assertEqual(self.store.get("x_search_failed"), self.DAY)
        eng.xf.search = lambda q, cursor=None: (_ for _ in ()).throw(AssertionError("search tried again the next day"))
        with contextlib.redirect_stdout(io.StringIO()):
            eng.step_x_research("2026-11-17")                                                    # next day: still inside the 3 days
        eng.xf.search = orig
        from night import creator_feed
        self.assertTrue(creator_feed.search_allowed(self.store, "2026-11-19"))                   # 3 days later it may be tried again


class FactsTests(Env):
    def facts(self, day="2026-11-16", feed=None):
        return facts_mod.Facts(self.store, self.door, self.xf(day), feed if feed is not None else sources.pixels_post(self.feedsrv["url"]), day)

    def test_the_daily_post_is_fresh_news_first_then_a_wiki_tip_and_never_repeats(self):
        f = self.facts(feed=[dict(it, published="") for it in sources.pixels_post(self.feedsrv["url"])])
        s = f.daily()
        self.assertTrue(s["ok"] and "Neon Zone" in s["topic"] and "confirmed news" in s["facts"])
        self.store.mark_seen("news-used", s["news_key"])
        f2 = self.facts(feed=[dict(it, published="") for it in sources.pixels_post(self.feedsrv["url"])])
        self.assertNotEqual(f2.daily()["topic"], s["topic"])
        f3 = self.facts(feed=[])
        tip = f3.daily()                                                                    # (the fake wiki's page is Intermediate: beginner pages are never used)
        self.assertTrue(tip["ok"] and tip["topic"].startswith("wiki tip") and tip["link"] == "https://www.pixelsdojo.xyz/pages/farming-basics")
        self.store.add_ledger("2026-11-16", "X", tip["link"], tip["topic"])
        self.assertFalse(self.facts(feed=[]).tip()["ok"])                                   # the only usable page is covered: a question, not a repeat

    def test_companion_promo_uses_a_real_answer_from_the_game_data_with_sources(self):
        s = self.facts().companion_promo()
        self.assertTrue(s["ok"])
        self.assertIn("Clayum Matrix is mined in the Clayum Mine.", s["facts"])
        self.assertIn("Sources: catalog: Clayum Matrix", s["facts"])
        self.assertTrue(s["link"].endswith("/companion"))
        self.door_state["lookup_found"] = False
        self.assertFalse(self.facts().companion_promo()["ok"])                              # nothing found: a question, never an invented example

    def test_nft_promo_and_week_ahead(self):
        n = self.facts().nft_promo()
        self.assertTrue(n["ok"] and n["link"].endswith("/merch") and "prices" in n["instruction"])
        w = self.facts(feed=[dict(it, is_event=sources.is_event(it)) for it in sources.pixels_post(self.feedsrv["url"])]).week_ahead()
        self.assertTrue(w["ok"] and "Farming Festival" in w["facts"])
        self.assertFalse(self.facts(feed=[]).week_ahead()["ok"])

    def test_creator_spotlight_picks_the_best_post_from_the_listed_creators_timelines_without_any_search(self):
        from night import creator_feed, creators
        creators.save(self.store, ["FarmQueen", "BuilderBob", "QuietCat"])
        f = self.facts()
        with contextlib.redirect_stdout(io.StringIO()):
            stats = creator_feed.refresh(self.store, f.xf, creators.get(self.store))
        self.assertEqual((stats["read"], stats["calls"]), (["FarmQueen", "BuilderBob", "QuietCat"], 3))        # 3 timelines by handle
        s = f.creator_spotlight()
        self.assertTrue(s["ok"])
        self.assertEqual(s["creator"], "FarmQueen")                                                       # 321 likes; the retweet (999) is never a candidate
        self.assertIn("@FarmQueen", s["instruction"])
        self.assertIn("twitter.com/FarmQueen/status/77001", s["facts"])
        self.assertNotIn("Add this post to Dojo Picks by hand", s.get("note") or "")
        self.assertEqual([c for c in self.xsrv["calls"] if "/tweets/search" in c], [])
        self.assertEqual(f.xf.used_today(), 3)                                                            # the spotlight itself costs no call

    def test_the_creators_are_read_in_turn_inside_the_nightly_call_budget_and_the_ids_are_remembered(self):
        from night import creator_feed, creators
        creators.save(self.store, ["FarmQueen", "BuilderBob", "QuietCat"])
        xf = self.xf()
        with contextlib.redirect_stdout(io.StringIO()):
            s1 = creator_feed.refresh(self.store, xf, creators.get(self.store), max_calls=2)
            s2 = creator_feed.refresh(self.store, xf, creators.get(self.store), max_calls=2)
        self.assertEqual((s1["read"], s1["calls"]), (["FarmQueen", "BuilderBob"], 2))                       # one call each: by handle, no id lookup
        self.assertEqual(s2["read"][0], "QuietCat")                                                        # the next night starts where the last one stopped
        self.assertIsNone(self.store.get("x_uid:farmqueen"))                                                  # no ids are kept any more
        with contextlib.redirect_stdout(io.StringIO()):
            s3 = creator_feed.refresh(self.store, xf, ["FarmQueen"], max_calls=4)
        self.assertEqual(s3["calls"], 1)
        with contextlib.redirect_stdout(io.StringIO()):
            s4 = creator_feed.refresh(self.store, xf, creators.get(self.store), max_calls=50, reserve=xf.remaining())
        self.assertEqual(s4["calls"], 0)                                                                   # the reserve of the daily cap is never spent

    def test_creator_spotlight_asks_when_the_list_is_empty_or_nobody_has_a_post(self):
        s = self.facts().creator_spotlight()
        self.assertIn("creator list is empty", s["ask"])
        from night import creators
        creators.save(self.store, ["FarmQueen"])
        self.assertIn("None of the 1 creators", self.facts().creator_spotlight()["ask"])

    def test_creator_spotlight_asks_when_xflux_is_missing_or_down(self):
        f = facts_mod.Facts(self.store, self.door, self.xf(key=""), [], "2026-11-16")
        self.assertIn("reply note", f.creator_spotlight()["ask"])
        self.assertFalse(self.facts().creator_spotlight()["ok"])

    def test_a_wiki_article_needs_enough_real_facts_otherwise_it_is_a_question(self):
        self.store.seed()
        s = self.facts().wiki_article()                                                       # Honey: the game data lookup is the only source here
        self.assertTrue(s["ok"] or "do not have enough information" in s["ask"])
        self.door_state["lookup_found"] = False
        s2 = self.facts(feed=[]).wiki_article()
        self.assertFalse(s2["ok"])
        self.assertIn("Honey", s2["topic"])
        self.assertIn("Type: note N", s2["ask"])


class ApprovalTests(Env):
    def setUp(self):
        super().setUp()
        self.day = "2026-11-16"
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.day)
        self.i1 = self.store.add_item(self.day, "daily", "post", "X", "tip farming", "gm @pixels_online water crops https://www.pixelsdojo.xyz/pages/farming-basics",
                                      link="https://www.pixelsdojo.xyz/pages/farming-basics", writer="p1/m", checker="p2/m", payload={"facts": "Water crops daily."})
        self.i2 = self.store.add_item(self.day, "companion_promo", "post", "X", "companion promo", "gm @pixels_online Companion https://www.pixelsdojo.xyz/companion", writer="p1/m", checker="p2/m")
        self.i3 = self.store.add_item(self.day, "creator_spotlight", "post", "X", "spotlight", "gm @pixels_online @farmqueen", flags=["checker: unclear"], writer="p1/m", checker="p2/m")
        self.store.put("list_day", self.day)
        self.listing = approvals.render_list(self.store, self.day)

    def test_the_list_is_numbered_flags_warnings_and_names_the_two_models(self):
        self.assertIn("1. X post - gm @pixels_online water crops", self.listing)
        self.assertIn("3. X post - gm @pixels_online @farmqueen\n   ⚠ My second reader was not sure about it. Type show 3 to read it.", self.listing)
        self.assertIn("written by p1/m, checked by p2/m", self.a.handle("show 1"))                # the two models are named in "show N", not in the list
        self.assertIn("Type show 1 to read one in full", self.listing)

    def test_yes_approves_records_the_ledger_and_confirms_with_one_short_line(self):
        r = self.a.handle("yes 1 3")
        self.assertEqual(r.split("\n\n")[0], "Saved in your 'Ready to post' file in the WebUI (2 items).")          # one short line: the text itself is in the WebUI file
        self.assertIn("Final text (copy and post):\ngm @pixels_online water crops", r)                # until the WebUI file is confirmed: the final text comes to Telegram too
        self.assertEqual(r.count("Final text (copy and post)"), 2)
        self.assertIn("gm @pixels_online water crops", open(ready.FILE).read())
        self.assertEqual(self.store.item(self.i1)["status"], "approved")
        self.assertEqual(self.store.item(self.i3)["status"], "approved")
        self.assertEqual(self.store.item(self.i2)["status"], "pending")
        self.assertIsNotNone(self.store.covered("tip farming"))                              # approved = covered: no repeats
        self.assertIsNone(self.store.covered("companion promo"))

    def test_no_rejects_and_does_not_count_as_covered(self):
        self.assertIn("Number 2 is rejected", self.a.handle("no 2"))
        self.assertEqual(self.store.item(self.i2)["status"], "rejected")
        self.assertIsNone(self.store.covered("companion promo"))
        self.assertIn("1 is already", self.a.handle("yes 1 \n") and self.a.handle("yes 1"))

    def test_yes_all_and_the_closing_line(self):
        r = self.a.handle("yes all")
        self.assertIn("That was everything on today's list.", r)
        self.assertEqual({it["status"] for it in self.store.items_for(self.day)}, {"approved"})

    def test_edit_rewrites_through_the_writer_and_sends_it_back_for_a_yes(self):
        r = self.a.handle("edit 2: shorter")
        self.assertIn("Number 2 is rewritten. Here it is:", r)
        self.assertIn("short edit", r)
        self.assertIn("Type yes 2 to approve it.", r)
        self.assertEqual(self.store.item(self.i2)["status"], "pending")
        self.assertEqual(self.store.item(self.i2)["revision"], 2)
        self.assertTrue(any("TASK: EDIT" in c["last_user"] and "shorter" in c["last_user"] for c in self.calls("p1")))

    def test_show_note_giveaway_status_list_help_and_garbage(self):
        self.assertIn("3. X post", self.a.handle("show 3"))
        self.assertIn("Saturday 12 Dec", self.a.handle("giveaway 2026-12-12"))
        self.assertEqual(self.store.get("giveaway_date"), "2026-12-12")
        self.assertIn("3 waiting for your answer", self.a.handle("status"))
        self.assertIn("Hi Lizzy, it is Monday 16 Nov", self.a.handle("list"))
        real = llm.complete
        llm.complete = lambda *a, **k: (_ for _ in ()).throw(llm.LLMUnavailable("no model could answer"))
        try:
            fallback = self.a.handle("blah")
        finally:
            llm.complete = real
        self.assertIn("type a command", fallback.lower())
        self.assertNotIn("Daily list", fallback)
        self.assertIn("not on today's list", self.a.handle("yes 9"))

    def test_a_question_is_answered_with_note_and_cannot_be_approved(self):
        self.store.seed()
        idea = self.store.ideas(needs_ok=False)[0]
        q = self.store.add_item(self.day, "wiki_article_1", "question", "—", idea["text"], "For the article I have too few facts.", idea_id=idea["id"])
        approvals.render_list(self.store, self.day)
        n = self.store.item(q)["number"]
        asked = self.a.handle("yes %d" % n)
        self.assertNotIn("is a question, not a post", asked)
        self.assertIn("question", asked.lower())
        self.assertEqual(self.store.item(q)["status"], "pending")
        self.assertIn("noted", self.a.handle("note %d: Guilds let players team up" % n))
        row = self.store.one("SELECT notes, needs FROM ideas WHERE id = ?", (idea["id"],))
        self.assertIn("Guilds let players team up", row["notes"])
        self.assertIsNone(row["needs"])

    def test_approving_a_wiki_article_creates_a_DRAFT_through_the_door_never_a_publish(self):
        article = {"title": "Honey in Pixels", "summary": "How honey works in Pixels and where players can find it every single day.", "category": "Farming", "difficulty": "Beginner",
                   "keywords": ["honey"], "blocks": [{"type": "h2", "text": "Where"}, {"type": "p", "text": "Find bees."}]}
        w = self.store.add_item(self.day, "wiki_article_1", "wiki_article", "X", "Honey wiki article", "gm @pixels_online new article", payload={"article": article, "facts": "x"})
        approvals.render_list(self.store, self.day)
        n = self.store.item(w)["number"]
        r = self.a.handle("yes %d" % n)
        self.assertIn("Saved as a wiki draft (nobody can see it yet)", r)
        self.assertEqual(self.door_state["drafts"][0]["status"], "draft")
        self.assertEqual([c for c in self.door_state["calls"] if c[0] == "POST"][0][2]["idempotency_key"], "pixin-item-%d" % w)
        self.assertEqual(self.store.item(w)["status"], "approved")

    def test_a_door_refusal_means_the_article_is_not_approved(self):
        w = self.store.add_item(self.day, "wiki_article_1", "wiki_article", "X", "Honey wiki article", "x", payload={"article": {"title": "t", "status": "published"}})
        approvals.render_list(self.store, self.day)
        n = self.store.item(w)["number"]
        r = self.a.handle("yes %d" % n)
        self.assertIn("NOT approved yet", r)
        self.assertEqual(self.store.item(w)["status"], "pending")

    def test_approving_the_voice_guide_saves_it_for_every_later_draft(self):
        v = self.store.add_item(self.day, "voice_guide", "voice_guide", "—", "voice guide", "Open with gm. Short. Link last.", writer="p1/m")
        approvals.render_list(self.store, self.day)
        n = self.store.item(v)["number"]
        self.assertIn("I saved your writing style", self.a.handle("yes %d" % n))
        self.assertIn("Open with gm. Short. Link last.", open(writer.VOICE_FILE).read())
        self.assertIn("Open with gm.", writer.system_prompt())


class TelegramTests(Env):
    def test_the_reply_grammar(self):
        P = telegram.parse_reply
        self.assertEqual(P("yes 1 3"), ("yes", [1, 3]))
        self.assertEqual(P("No 2"), ("no", [2]))
        self.assertEqual(P("edit 2: shorter"), ("edit", [2], "shorter"))
        self.assertEqual(P("yes all"), ("yes", "all"))
        self.assertEqual(P("giveaway 2026-12-12"), ("giveaway", "2026-12-12"))
        self.assertEqual(P("hello there"), ("unknown",))
        self.assertEqual(P("yes"), ("unknown",))

    def test_only_the_owners_chat_is_answered_everyone_else_is_ignored(self):
        eng = self.engine()
        self.store.add_item("2026-11-16", "daily", "post", "X", "tip", "gm @pixels_online x")
        self.store.put("list_day", "2026-11-16")
        approvals.render_list(self.store, "2026-11-16")
        self.tg["inject"]("999", "yes 1")                                                  # a stranger
        self.tg["inject"](nf.TG_CHAT, "yes 1")
        eng.poll_once(timeout=0)
        self.assertEqual(self.store.item(1)["status"], "approved")
        self.assertEqual([m["chat"] for m in self.tg["sent"]], [nf.TG_CHAT])                # only the owner got an answer
        self.assertEqual(eng.bot.ignored, 1)

    def test_long_lists_are_split_under_telegrams_limit_at_line_ends(self):
        n = self.bot().send("\n".join("line %04d " % i + "x" * 60 for i in range(150)))
        self.assertGreaterEqual(n, 2)
        self.assertTrue(all(len(m["text"]) <= 4096 for m in self.tg["sent"]))
        self.assertEqual("\n".join(m["text"] for m in self.tg["sent"]).count("line "), 150)

    def test_updates_are_not_read_twice_and_the_token_never_appears_in_an_error(self):
        eng = self.engine()
        self.tg["inject"](nf.TG_CHAT, "list")
        self.assertEqual(eng.poll_once(timeout=0), 1)
        self.assertEqual(eng.poll_once(timeout=0), 0)
        bad = telegram.Bot("999:WRONG-token", nf.TG_CHAT)
        with self.assertRaises(telegram.TelegramError) as cm:
            bad.send("hi")
        self.assertNotIn("WRONG-token", str(cm.exception))
        self.assertGreater(self.tg["bad_calls"], 0)

    def test_hermes_telegram_variables_are_not_what_this_bot_reads(self):
        os.environ.pop("PIXIN_TELEGRAM_BOT_TOKEN", None)
        os.environ["TELEGRAM_BOT_TOKEN"] = "111:hermes"
        self.assertFalse(telegram.configured())


class EngineTests(Env):
    DAY = "2026-11-16"          # a Monday: the Companion promo

    def test_a_whole_night_makes_the_two_slots_plus_extras_all_checked_and_numbered(self):
        eng = self.engine()
        eng.run_steps(self.DAY, only_due=False)
        items = self.store.items_for(self.DAY)
        kinds = {(i["slot"], i["kind"]) for i in items}
        self.assertIn(("daily", "post"), kinds)
        self.assertIn(("companion_promo", "post"), kinds)
        self.assertIn(("news", "news"), kinds)                                                # an extra, over and above the two
        posts = [i for i in items if i["slot"] in ("daily", "companion_promo")]
        self.assertEqual(len(posts), 2)                                                       # extras never replace a slot
        for i in posts:
            self.assertTrue(i["writer"].startswith("p1/") and i["checker"].startswith("p2/"), i)
            self.assertEqual(rules.rule_check(i["text"]), [])
        for step in ("news", "x_research", "voice_guide", "slots", "extras", "queue_files"):
            self.assertTrue(self.store.step_done(self.DAY, step), step)
        self.assertTrue(os.path.exists(os.path.join(runner.WORKSPACE, self.DAY + ".md")))

    def test_running_the_night_twice_makes_no_duplicates(self):
        eng = self.engine()
        eng.run_steps(self.DAY, only_due=False)
        n = len(self.store.items_for(self.DAY))
        calls = len(self.calls("p1")) + len(self.calls("p2"))
        eng2 = self.engine()
        eng2.run_steps(self.DAY, only_due=False)
        self.assertEqual(len(self.store.items_for(self.DAY)), n)
        self.assertEqual(len(self.calls("p1")) + len(self.calls("p2")), calls)               # not a single extra model call

    def test_a_step_that_fails_is_recorded_and_the_rest_continue_and_it_resumes_later(self):
        eng = self.engine()
        orig = eng.step_news
        eng.step_news = lambda day: (_ for _ in ()).throw(RuntimeError("feed exploded"))
        eng.run_steps(self.DAY, only_due=False)
        self.assertFalse(self.store.step_done(self.DAY, "news"))
        self.assertTrue(self.store.step_done(self.DAY, "slots"))
        eng.step_news = orig
        eng.run_steps(self.DAY, only_due=False)
        self.assertTrue(self.store.step_done(self.DAY, "news"))

    def test_xflux_stays_inside_the_cap_during_a_night(self):
        eng = self.engine()
        eng.run_steps(self.DAY, only_due=False)
        self.assertLessEqual(self.store.used(self.DAY, "xflux"), 25)
        self.assertGreaterEqual(self.store.used(self.DAY, "xflux"), 1)
        self.assertEqual(set(self.xsrv["methods"]), {"GET"})

    def test_the_voice_guide_job_reads_the_old_posts_and_puts_a_draft_in_the_list(self):
        eng = self.engine()
        eng.run_steps(self.DAY, only_due=False)
        guides = [i for i in self.store.items_for(self.DAY) if i["kind"] == "voice_guide"]
        self.assertEqual(len(guides), 1)
        self.assertIn("Voice guide", guides[0]["text"])
        self.assertEqual(self.store.get("voice_guide_drafted"), "yes")
        timeline_calls = [c for c in self.xsrv["calls"] if c.startswith("/api/v1/users/pixelsdojo/tweets")]
        self.assertEqual(len(timeline_calls), 2)                                              # two pages: 12 posts, then the cursor ended
        eng3 = self.engine()
        self.store.exec("DELETE FROM runs")
        eng3.run_steps(self.DAY, only_due=False)
        self.assertEqual(len([i for i in self.store.items_for(self.DAY) if i["kind"] == "voice_guide"]), 1)      # not drafted twice

    def test_a_slot_with_too_few_facts_becomes_a_question_not_an_invention(self):
        self.door_state["lookup_found"] = False
        eng = self.engine()
        eng.run_steps(self.DAY, only_due=False)
        q = [i for i in self.store.items_for(self.DAY) if i["slot"] == "companion_promo"]
        self.assertEqual(q[0]["kind"], "question")
        self.assertIn("could not get a fresh example", q[0]["text"])

    def test_tick_runs_each_step_at_its_time_and_sends_the_list_once_at_0430(self):
        eng = self.engine()
        os.environ["PIXIN_NIGHT_NOW"] = at(self.DAY, 0, 30).isoformat()
        eng.tick()
        self.assertEqual(self.store.items_for(self.DAY), [])                                  # before 01:00 nothing runs
        os.environ["PIXIN_NIGHT_NOW"] = at(self.DAY, 1, 5).isoformat()
        eng.tick()
        self.assertTrue(self.store.step_done(self.DAY, "news"))
        self.assertFalse(self.store.step_done(self.DAY, "slots"))                             # slots are due at 02:00
        os.environ["PIXIN_NIGHT_NOW"] = at(self.DAY, 3, 40).isoformat()
        eng.tick()
        self.assertTrue(self.store.step_done(self.DAY, "queue_files"))
        self.assertEqual([m for m in self.tg["sent"] if "Hi Lizzy, it is" in m["text"]], [])    # no LIST before 04:30 (an event alert may go out at once)
        os.environ["PIXIN_NIGHT_NOW"] = at(self.DAY, 4, 31).isoformat()
        eng.tick()
        eng.tick()
        lists = [m for m in self.tg["sent"] if "Hi Lizzy, it is Monday 16 Nov" in m["text"]]
        self.assertEqual(len(lists), 1)                                                       # exactly one list
        self.assertNotIn("sent late", lists[0]["text"])
        self.assertEqual(self.store.get("list_day"), self.DAY)

    def test_a_restart_at_0900_catches_up_and_sends_the_list_late_once(self):
        eng = self.engine()
        os.environ["PIXIN_NIGHT_NOW"] = at(self.DAY, 9, 0).isoformat()
        eng.tick()
        eng.tick()
        lists = [m for m in self.tg["sent"] if "Hi Lizzy, it is" in m["text"]]
        self.assertEqual(len(lists), 1)
        self.assertIn("sent late", lists[0]["text"])
        self.assertGreaterEqual(len(self.store.items_for(self.DAY)), 3)

    def test_replies_over_telegram_update_the_tracker_end_to_end(self):
        eng = self.engine()
        os.environ["PIXIN_NIGHT_NOW"] = at(self.DAY, 4, 31).isoformat()
        eng.tick()
        self.tg["inject"](nf.TG_CHAT, "yes 1")
        self.tg["inject"](nf.TG_CHAT, "no 2")
        self.tg["inject"](nf.TG_CHAT, "edit 3: shorter")
        eng.poll_once(timeout=0)
        items = self.store.items_for(self.DAY)
        self.assertEqual([i["kind"] for i in items][:2], ["voice_guide", "post"])             # the first night: the voice guide draft, then the daily post
        self.assertEqual([i["status"] for i in items][:2], ["approved", "rejected"])
        texts = "\n".join(m["text"] for m in self.tg["sent"])
        self.assertIn("Number 1 is approved. I saved your writing style", texts)
        self.assertIn("Number 2 is rejected", texts)
        self.assertIn("Number 3 is rewritten", texts)
        self.assertTrue(os.path.exists(writer.VOICE_FILE))
        self.assertIsNotNone(self.store.covered("voice guide"))                               # approved goes into the ledger

    def test_events_are_alerted_at_once_and_the_giveaway_is_reminded_a_week_ahead(self):
        eng = self.engine()
        eng.prepare(self.DAY)
        eng.step_news(self.DAY)
        alerts = [m["text"] for m in self.tg["sent"] if m["text"].startswith("🔔")]
        self.assertTrue(any("Farming Festival" in a for a in alerts))
        self.store.put("giveaway_date", "2026-11-23")
        eng.giveaway(self.DAY)
        g = [i for i in self.store.items_for(self.DAY) if i["kind"] == "giveaway"]
        self.assertEqual(len(g), 1)
        self.assertIn("a week away", g[0]["text"])

    def test_no_telegram_variables_means_files_only_and_no_crash(self):
        eng = self.engine(bot=False)
        os.environ["PIXIN_NIGHT_NOW"] = at(self.DAY, 4, 31).isoformat()
        eng.tick()
        self.assertTrue(os.path.exists(os.path.join(runner.WORKSPACE, self.DAY + ".md")))
        self.assertEqual(self.tg["sent"], [])

    def test_the_wiki_article_slot_builds_a_draft_payload_with_blocks_for_the_door(self):
        self.door_state["pages"] = self.door_state["pages"]
        eng = self.engine()
        day = "2026-11-17"                                                                     # a Tuesday: wiki article #1
        self.store.seed()
        self.store.add_idea("Honey wiki article", "coverage", notes="Honey comes from bees. Bees live in hives. Players collect honey every day and use it in recipes. " * 6)
        eng.prepare(day)
        eng.step_slots(day)
        art = [i for i in self.store.items_for(day) if i["slot"] == "wiki_article_1"][0]
        self.assertIn(art["kind"], ("wiki_article", "question"))


class VoiceJobTests(Env):
    def test_the_blocks_converter_builds_only_structured_blocks(self):
        t, s, b = runner.blocks_from_text("TITLE: Honey\nSUMMARY: How honey works in Pixels and where players find it every day.\nTLDR: Honey comes from bees.\n## Where\nFind bees.\n- one\n- two\n### Tips\nBe quick.")
        self.assertEqual((t, s), ("Honey", "How honey works in Pixels and where players find it every day."))
        self.assertEqual([x["type"] for x in b], ["tldr", "h2", "p", "ul", "h3", "p"])
        self.assertTrue(all(set(x) <= {"type", "text", "items"} for x in b))

    def test_the_study_leaves_room_in_the_cap(self):
        xf = self.xf()
        for _ in range(21):
            self.store.take("2026-11-16", "xflux", 25)
        posts, calls, problem = voice.study(xf)
        self.assertEqual((calls, xf.remaining()), (1, 3))                                     # one more call is allowed; the last 3 of the day stay for the night's own research
        self.store.take("2026-11-16", "xflux", 25)
        self.assertEqual(voice.study(xf)[1], 0)


class JobsAndWiringTests(Env):
    def run_job(self, name):
        import night_job
        buf = io.StringIO()
        os.environ["PIXIN_NIGHT_NOW"] = at("2026-11-16", 10, 0).isoformat()
        os.environ.update(PIXIN_TELEGRAM_BOT_TOKEN=nf.TG_TOKEN, PIXIN_TELEGRAM_CHAT_ID=nf.TG_CHAT, XFLUX_API_KEY=nf.XFLUX_KEY, PIXIN_WIKI_TOKEN=fake_door.TOKEN,
                          PIXIN_WIKI_BASE_URL=self.door_url, PIXIN_TRACKER_DB=os.path.join(self.tmp, "tracker.db"), PIXIN_NEWS_FEED_URL=self.feedsrv["url"])
        with contextlib.redirect_stdout(buf):
            code = night_job.main([name])
        return code, buf.getvalue()

    def test_xflux_test_shows_what_came_back_and_how_many_calls_it_used(self):
        code, out = self.run_job("xflux_test")
        self.assertEqual(code, 0, out)
        self.assertIn("timeline pixelsdojo (by handle): 6 tweet-like objects recognised; next page cursor: yes", out)
        self.assertIn("timeline pixels_online (by handle): 2 tweet-like objects recognised; next page cursor: yes", out)       # X-API-v2 shape: data + includes + meta.next_token
        self.assertIn("search from:pixels_online: 1 tweet-like objects recognised", out)
        self.assertIn("structure: top-level: data(list[2]), includes(dict), meta(dict)", out)
        self.assertIn("first item: id(str), text(str), author_id(str), created_at(str), public_metrics{like_count,retweet_count}", out)
        self.assertIn("https://twitter.com/pixels_online/status/9101", out)                                          # author found through includes.users; never x.com
        self.assertIn("calls used today: 3 of 25", out)                                                              # two timelines + one search: 3 calls
        self.assertEqual(len(self.xsrv["calls"]), 3)
        self.assertEqual(self.xsrv["calls"][2], "/api/v1/search?q=from%3Apixels_online&limit=3")
        self.assertNotIn(nf.XFLUX_KEY, out)

    def test_the_parser_reads_the_common_response_shapes_and_describe_shows_only_the_shape(self):
        v2 = {"data": [{"id": "1", "text": "hello world", "author_id": "11", "public_metrics": {"like_count": 5}}], "includes": {"users": [{"id": "11", "username": "ann"}]},
              "meta": {"next_token": "abc", "result_count": 1}}
        t = xflux.extract_tweets(v2)
        self.assertEqual((t[0]["id"], t[0]["likes"], t[0]["url"]), ("1", 5, "https://twitter.com/ann/status/1"))
        self.assertEqual(xflux.next_cursor(v2), "abc")
        rest = {"data": {"timeline": [{"rest_id": "22", "legacy": {"full_text": "legacy text", "favorite_count": 7}, "core": {"user_results": {"result": {"legacy": {"screen_name": "bob"}}}}}]}}
        t = xflux.extract_tweets(rest)
        self.assertEqual((t[0]["id"], t[0]["text"], t[0]["likes"], t[0]["url"]), ("22", "legacy text", 7, "https://twitter.com/bob/status/22"))
        plain = {"data": [{"id": 33, "content": "plain content", "likes": "9", "url": "https://x.com/cat/status/33"}], "pagination": {"nextCursor": "zz"}}
        t = xflux.extract_tweets(plain)
        self.assertEqual((t[0]["text"], t[0]["likes"], t[0]["url"]), ("plain content", 9, "https://twitter.com/cat/status/33"))      # x.com never survives
        self.assertEqual(xflux.next_cursor(plain), "zz")
        self.assertEqual(xflux.extract_tweets({"data": [{"name": "no text here"}]}), [])
        d = xflux.describe({"data": [{"id": "1", "text": "SECRET VALUE", "x": {"a": 1}}], "meta": {"n": 1}})
        self.assertIn("data(list[1])", d)
        self.assertIn("x{a}", d)
        self.assertNotIn("SECRET VALUE", d)                                                    # keys and types only, never values
        self.assertLessEqual(len(xflux.describe({"data": [{"k%d" % i: "v" for i in range(40)}]})), 300)

    def test_xflux_test_says_what_to_set_when_the_path_is_wrong(self):
        os.environ["XFLUX_PATH_TIMELINE"] = "/nope/{username}"
        code, out = self.run_job("xflux_test")
        self.assertIn("XFLUX_PATH_TIMELINE", out)                                          # the job names the Railway variable that overrides the right path
        self.assertIn("failed", out)

    def test_telegram_test_names_the_bot_and_never_shows_the_token(self):
        code, out = self.run_job("telegram_test")
        self.assertEqual(code, 0, out)
        self.assertIn("the bot is @pixin_test_bot", out)
        self.assertNotIn(nf.TG_TOKEN, out)
        self.assertTrue(any("Your Telegram is connected" in m["text"] for m in self.tg["sent"]))

    def test_night_now_tracker_and_queue_jobs(self):
        code, out = self.run_job("night_now")
        self.assertEqual(code, 0, out)
        self.assertIn("done:", out)
        self.assertTrue(any("Hi Lizzy, it is" in m["text"] for m in self.tg["sent"]))
        code, out = self.run_job("tracker")
        self.assertIn("ledger", out)
        self.assertIn("AMA recap 11 Nov 2026", out)
        self.assertIn("idea bank:", out)
        self.assertIn("xflux calls today:", out)
        code, out = self.run_job("queue")
        self.assertIn("Hi Lizzy, it is Monday 16 Nov", out)

    def test_unknown_job(self):
        import night_job
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(night_job.main(["nope"]), 2)

    def test_the_service_is_wired_in_the_image_and_in_run_once(self):
        import run_once
        for name in ("night_now", "xflux_test", "tracker", "queue", "voice_guide", "telegram_test"):
            self.assertEqual(run_once.parse(name), (name, None), name)
            self.assertEqual(run_once.JOBS[name], [[os.path.join(ROOT, "pixin", "night_job.py"), name]])
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as fh:
            d = fh.read()
        self.assertIn("pixin-night", d)
        with open(os.path.join(ROOT, "railway", "s6", "pixin-night", "run"), encoding="utf-8") as fh:
            run = fh.read()
        self.assertIn("s6-setuidgid hermes", run)
        self.assertIn("night_main.py", run)
        self.assertNotIn("TOKEN", run)
        with open(os.path.join(ROOT, "railway", "s6", "pixin-night", "type"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), "longrun")

    def test_nothing_in_the_night_code_can_post_to_x_or_publish_to_the_wiki(self):
        import glob
        for f in glob.glob(os.path.join(ROOT, "pixin", "night", "*.py")) + [os.path.join(ROOT, "pixin", "night_job.py")]:
            with open(f, encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotRegex(src, r"method=\"(POST|PUT|DELETE|PATCH)\"" if not any(w in f for w in ("telegram", "llm", "xpost")) else r"NEVER-MATCHES-XYZ", f)
            self.assertNotIn("api.twitter.com", src, f)
            if "xpost" not in f:
                self.assertNotIn("api.x.com", src, f)                                           # the ONE file that may post to X is xpost.py (off unless X_POSTING is on)
            self.assertNotIn("status=published", src, f)

    def test_the_one_poster_to_x_is_off_unless_switched_on(self):
        from night import xpost
        self.assertFalse(xpost.enabled({}))
        self.assertFalse(xpost.enabled({"X_POSTING": "off"}))
        self.assertEqual(xpost.tick(None, print, print, env={"X_POSTING": "on"}), "")            # on, but the X posting variables are missing: nothing happens (the store is not even touched)
        with open(os.path.join(ROOT, "pixin", "night", "xpost.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertEqual(src.count("api.x.com"), 4)                                            # tweets, users/me, retweets, OAuth 2.0 token refresh
        self.assertIn("/2/tweets", src)
        self.assertIn("/2/users/me", src)
        self.assertIn("/retweets", src)
        self.assertIn("/2/oauth2/token", src)

    def test_the_kill_switch(self):
        os.environ["PIXIN_NIGHT"] = "off"
        done = threading.Event()

        def run():
            try:
                runner.serve()
            except BaseException:
                pass
        buf = io.StringIO()
        t = threading.Thread(target=lambda: (contextlib.redirect_stdout(buf).__enter__(), run()), daemon=True)
        t.start()
        t.join(1.5)
        self.assertTrue(t.is_alive())                                                         # switched off: it just waits, it does not start working


if __name__ == "__main__":
    unittest.main()


class ReadyFileTests(Env):
    DAY = "2026-11-16"

    def test_the_final_text_can_be_switched_off(self):
        os.environ["PIXIN_SEND_FINAL_TEXT"] = "no"
        a = approvals.Approvals(self.store, day_fn=lambda: self.DAY)
        self.store.put("list_day", self.DAY)
        self.store.add_item(self.DAY, "daily", "post", "X", "t", "gm @pixels_online x", writer="p1/m", checker="p2/m")
        self.store.number_items(self.DAY)
        self.assertEqual(a.handle("yes 1").split("\n\n")[0], "Saved in your 'Ready to post' file in the WebUI (1 item).")

    def test_the_file_is_written_only_to_the_one_workspace(self):
        state, other = os.path.join(self.tmp, "webui"), os.path.join(self.tmp, "ws-other")
        os.makedirs(state)
        os.makedirs(other)
        with open(os.path.join(state, "workspaces.json"), "w") as fh:
            json.dump([{"path": other, "name": "Other"}], fh)
        os.environ["HERMES_WEBUI_STATE_DIR"] = state
        path = ready.write(self.store)
        self.assertTrue(os.path.exists(path))
        self.assertFalse(os.path.exists(os.path.join(other, "Ready to post.md")))                   # no copies elsewhere

    def test_ready_check_reports_path_owner_permissions_and_the_webui_workspaces(self):
        state, other = os.path.join(self.tmp, "webui"), os.path.join(self.tmp, "ws-other")
        os.makedirs(state)
        os.makedirs(other)
        with open(os.path.join(state, "last_workspace.txt"), "w") as fh:
            fh.write(other)
        os.environ.update(HERMES_WEBUI_STATE_DIR=state, HERMES_WEBUI_DEFAULT_WORKSPACE=os.path.dirname(ready.FILE))
        import night_job
        buf = io.StringIO()
        eng = self.engine()
        with contextlib.redirect_stdout(buf):
            code = night_job.job_ready_check(eng, "2026-11-16")
        out = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Ready to post file path", out)
        self.assertIn("file %s: exists=yes owner=" % ready.FILE, out)
        self.assertIn("mode=", out)
        self.assertIn("workspace folders the WebUI knows", out)
        self.assertIn("%s: folder exists=True, has the file=False" % other, out)


class ReadyAndBasicTests(Env):
    """The 'Ready to post' WebUI file and the mid-to-advanced content rule (owner, 16 Nov)."""
    DAY = "2026-11-16"

    def setUp(self):
        super().setUp()
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)
        self.store.put("list_day", self.DAY)

    def item(self, slot, kind, text, topic=None):
        return self.store.add_item(self.DAY, slot, kind, "X", topic or slot, text, writer="p1/m", checker="p2/m")

    def test_the_file_has_only_approved_posts_newest_first_with_final_text_only(self):
        a = self.item("daily", "post", "gm @pixels_online first post")
        b = self.item("hints", "post", "gm @pixels_online second post")
        c = self.item("nft", "post", "gm @pixels_online discarded post")
        self.store.number_items(self.DAY)
        self.a.handle("yes 1")
        self.a.handle("no 3")
        self.a.handle("yes 2")
        text = open(ready.FILE).read()
        self.assertLess(text.index("second post"), text.index("first post"))                  # newest first
        self.assertNotIn("discarded post", text)
        self.assertEqual(text.count("```"), 4)                                                # each approved post is one box
        for block in text.split("```")[1::2]:
            self.assertTrue(block.strip().startswith("gm @pixels_online") and "\n" not in block.strip())   # only the final text in the box
            self.assertNotRegex(block, r"^\s*\d+[.)]")
        self.assertEqual(self.store.item(c)["status"], "rejected")

    def test_a_thread_is_split_per_tweet_with_a_label_above_each_box(self):
        self.item("daily", "post", "gm @pixels_online one\n---\ntwo\n---\nthree https://www.pixelsdojo.xyz/x")
        self.store.number_items(self.DAY)
        self.a.handle("yes 1")
        text = open(ready.FILE).read()
        for i in (1, 2, 3):
            self.assertIn("**Tweet %d/3**\n\n```\n" % i, text)
        self.assertIn("```\ntwo\n```", text)
        self.assertNotIn("---", text.replace("```", ""))                                      # no separators inside or between boxes

    def test_telegram_gets_one_short_line_and_a_single_item_is_singular(self):
        self.item("daily", "post", "gm @pixels_online one")
        self.item("hints", "post", "gm @pixels_online two")
        self.store.number_items(self.DAY)
        self.assertEqual(self.a.handle("yes 1").split("\n\n")[0], "Saved in your 'Ready to post' file in the WebUI (1 item).")
        self.assertEqual(self.a.handle("no 2"), "Done. Number 2 is rejected and I will not use it.\n\nThat was everything on today's list. 🎉")
        self.assertEqual(open(ready.FILE).read().count("```"), 2)                             # rejected items never appear

    def test_if_the_file_cannot_be_written_the_text_comes_to_telegram(self):
        self.item("daily", "post", "gm @pixels_online one")
        self.store.number_items(self.DAY)
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY, ready_path="/proc/nope/Ready.md")
        r = a.handle("yes 1")
        self.assertIn("could not save", r)
        self.assertIn("gm @pixels_online one", r)

    def test_a_wiki_article_share_post_is_ready_too_and_the_draft_is_saved(self):
        art = {"title": "Honey", "summary": "How honey works in Pixels and where players find it every day.", "category": "Farming", "difficulty": "Intermediate",
               "keywords": ["honey"], "blocks": [{"type": "h2", "text": "Uses"}, {"type": "p", "text": "Honey is used in recipes. " * 8}]}
        self.store.add_item(self.DAY, "wiki_article_1", "wiki_article", "X", "Honey wiki article", "gm @pixels_online new article on honey", writer="p1/m", payload={"article": art})
        self.store.number_items(self.DAY)
        r = self.a.handle("yes 1")
        self.assertIn("Saved in your 'Ready to post' file in the WebUI (1 item).", r)
        self.assertIn("Saved as a wiki draft", r)
        self.assertIn("new article on honey", open(ready.FILE).read())

    def test_the_empty_file_exists_and_says_so(self):
        self.assertIn("Nothing waiting to be posted.", ready.render(self.store))
        ready.write(self.store)
        self.assertTrue(os.path.exists(ready.FILE))

    # ---- the too-basic list ----
    def test_the_list_is_seeded_with_clayum_and_the_idea_bank_never_suggests_it(self):
        self.store.seed()
        self.assertIn("Clayum", self.store.too_basic_terms())
        self.assertIsNone(self.store.add_idea("Where to get Clayum wiki article", "lizzy"))
        self.store.exec("INSERT INTO ideas (text, text_key, source, needs, added) VALUES ('Clayum farming guide', 'clayum farming guide', 'x', NULL, 'now')")
        self.assertNotIn("Clayum farming guide", [i["text"] for i in self.store.ideas(needs_ok=True)])
        self.assertIn("Honey wiki article", [i["text"] for i in self.store.ideas(needs_ok=True)])
        self.store.seed()
        self.assertEqual(self.store.too_basic_terms().count("Clayum"), 1)                      # seeding twice changes nothing

    def test_matching_ignores_case_plurals_and_hyphens(self):
        self.assertEqual(rules.basic_hit("Your first-day Tasks explained", ["first day tasks"]), "first day tasks")
        self.assertEqual(rules.basic_hit("clayum is great", ["Clayum"]), "Clayum")
        self.assertIsNone(rules.basic_hit("Soil efficiency maths", ["Clayum", "first day tasks"]))
        self.assertTrue(any(p.startswith("too basic") for p in rules.rule_check("gm @pixels_online get Clayum", basic_terms=["Clayum"])))

    def test_the_writer_prompt_has_the_audience_rule(self):
        sp = writer.system_prompt()
        self.assertIn("mid to advanced", sp)
        self.assertIn("where to get Clayum", sp)
        self.assertIn("hidden mechanics", sp)

    def test_the_checker_rejects_beginner_basics_so_the_owner_never_sees_it(self):
        with self.assertRaises(writer.TooBasic):
            writer.make("daily", "Write a tip", "BASICTEST water crops", log=lambda m: None)

    def test_a_writer_that_says_too_basic_raises_too_basic(self):
        with self.assertRaises(writer.TooBasic):
            writer.make("daily", "Write a tip", "TOOBASIC-ONLY facts", log=lambda m: None)

    def test_a_draft_about_a_never_post_topic_is_stopped_even_if_the_model_insists(self):
        with self.assertRaises(writer.TooBasic):
            writer.make("daily", "Write a tip", "facts", log=lambda m: None, basic_terms=["farming"])   # the fake model's draft is about farming

    def test_basic_by_telegram_rejects_and_lists_the_topic(self):
        self.item("daily", "post", "gm @pixels_online one", topic="wiki tip Soil basics")
        self.store.number_items(self.DAY)
        r = self.a.handle("basic 1")
        self.assertIn("Number 1 is rejected as too basic", r)
        self.assertEqual(self.store.items_for(self.DAY)[0]["status"], "rejected")
        self.assertIn("Soil basics", self.store.too_basic_terms())
        self.assertIn("I will never post or suggest \"clayum water\" again", self.a.handle("basic: clayum water"))
        self.assertEqual(telegram.parse_reply("basic 2 3"), ("basic", [2, 3]))
        self.assertEqual(telegram.parse_reply("basic: Honey"), ("basicterm", "Honey"))

    def test_beginner_wiki_pages_and_too_basic_titles_are_never_used_for_daily_tips(self):
        self.door_state["pages"][0]["difficulty"] = "Beginner"
        f = facts_mod.Facts(self.store, self.door, None, [], self.DAY)
        self.assertFalse(f.tip()["ok"])                                                       # the only long page is Beginner: a question, never a basic tip
        self.door_state["pages"][0]["difficulty"] = "Advanced"
        self.store.add_too_basic("Farming basics")
        self.assertFalse(facts_mod.Facts(self.store, self.door, None, [], self.DAY).tip()["ok"])
        self.assertNotIn("Clayum", " ".join(facts_mod.EXAMPLES))

    def test_the_night_skips_a_too_basic_pick_with_a_question_not_a_post_but_news_is_always_written(self):
        # Pixin's OWN pick (a wiki tip): beginner material is skipped with a question, nothing is counted as posted
        self.store.seed()
        os.environ["PIXIN_TRACKER_DB"] = self.store.path
        os.environ["PIXIN_NIGHT_NOW"] = at(self.DAY, 2, 5).isoformat()
        os.environ.update(PIXIN_WIKI_TOKEN=fake_door.TOKEN, PIXIN_WIKI_BASE_URL=self.door_url)
        self.door_state["pages"].insert(0, {"slug": "hidden-mechanics", "title": "Hidden mechanics", "summary": "x", "category": "Guides", "difficulty": "Advanced",
                                            "updated_at": "2026-11-01 10:00:00", "text": "TOOBASIC-ONLY " * 60, "words": 120, "keywords": ""})
        eng = runner.make_engine(self.DAY)
        eng.feed_fn = lambda: []                                          # this half is the wiki tip, not whatever the live Pixels Post says today
        eng.prepare(self.DAY)
        eng.step_slots(self.DAY)
        daily = [i for i in self.store.items_for(self.DAY) if i["slot"] == "daily"][0]
        self.assertEqual(daily["kind"], "question")
        self.assertIn("too basic", daily["text"])
        # Pixels NEWS is never refused for its level, even when the checker calls it basic
        self.store.exec("DELETE FROM items")
        import email.utils
        import time as _t
        eng2 = runner.make_engine(self.DAY)
        eng2.feed = [{"key": "k2", "title": "HUD update", "link": "https://pixelspost.substack.com/p/x", "published": email.utils.formatdate(_t.time() - 3600, usegmt=True),
                      "text": "BASICTEST the new HUD is live. " * 30, "is_event": False, "is_ama": False}]
        eng2.prepare(self.DAY)
        self.store.step(self.DAY, "slots", "pending")
        eng2.step_slots(self.DAY)
        news = [i for i in self.store.items_for(self.DAY) if i["slot"] == "daily"][0]
        self.assertEqual((news["kind"], news["status"]), ("post", "pending"))
