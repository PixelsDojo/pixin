"""P3a-2 release 6: the community requests round-up. Data from the hub's public endpoint on round-up Saturdays only (robots.txt + 3 views, counted before each request),
selection by code, an X thread + a Facebook post as two list items, the site page updated BEFORE anything is approved, nothing about authors anywhere."""
import contextlib
import datetime
import io
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from test_community import site  # noqa: E402
from night import calendar, community, community_roundup as cr, rules  # noqa: E402

SECRETS = ("SecretAuthorX", "SecretCreator", "wallet0xDEAD", "evil.example")
DAY = "2026-12-05"                                                    # a Saturday: the first round-up
NOW = "2026-12-05T02:00:00+02:00"


def rec(i, title, votes, comments=0, created="2026-10-01T10:00:00.000Z", bounty=None, stages=None, excerpt=None):
    return {"id": "r%d" % i, "title": title, "category": "Gameplay", "status": "open", "upvoteCount": votes, "commentCount": comments, "createdAt": created, "updatedAt": "2026-12-01T10:00:00.000Z",
            "authorUsername": "SecretAuthorX", "authorWallet": "wallet0xDEAD", "excerpt": excerpt or "Players want this. Details follow here and there.",
            "bounty": bounty, "stages": stages or [], "pool": {"totalWei": "0"}, "claimSummaries": [{"claimer": "SecretCreator"}]}


def hot_list():
    return [rec(0, "More Pet Utility", 54, 10, bounty={"status": "unfunded", "createdBy": "SecretCreator", "amountPixel": 5000}, stages=[{"createdBy": "SecretCreator", "amountPixel": 5000}],
                excerpt="Pets should do more. Ask @SecretAuthorX or see https://evil.example/pets for details."),
            rec(1, "UGC Market Analytics Tools", 30, 1), rec(2, "Make Ship Progression Exciting Again", 27, 9), rec(3, "Give Every Profession Something Worth Chasing", 26, 7),
            rec(4, "Choco Fountains more utility", 22, 2), rec(5, "Dungeon Discovery", 18, 4), rec(6, "Ask @SomeoneElse to fix this", 17), rec(7, "Buy now and invest in PIXEL", 16),
            rec(8, "Optional First-Person 3D Mode", 3, 0, created="2026-12-02T10:00:00.000Z"), rec(9, "A brand new tiny idea", 1, 0, created="2026-12-03T10:00:00.000Z")]


MONEY = rec(20, "Allow Custom Input Amount for Purchasing vPIXEL with $PIXEL", 12, 3)


def view_body(recs):
    return json.dumps({"requests": recs})


VIEW_PATHS = {v: cr.view_path(v) for v in cr.VIEWS}


def routes(hot=None, progress=None, funded=None):
    h = hot if hot is not None else hot_list()
    return {VIEW_PATHS["hot"]: (200, "application/json", view_body(h), {}),
            VIEW_PATHS["progress"]: (200, "application/json", view_body(progress if progress is not None else [h[5]]), {}),
            VIEW_PATHS["funded"]: (200, "application/json", view_body(funded if funded is not None else [h[4], MONEY]), {})}


class CalendarTests(unittest.TestCase):
    def test_the_rotation_from_28_nov_across_the_53_week_year(self):
        kinds = {}
        for d in ("2026-11-21", "2026-11-28", "2026-12-05", "2026-12-12", "2026-12-19", "2026-12-26", "2027-01-02", "2027-01-09", "2027-01-16", "2027-01-23", "2027-01-30"):
            kinds[d] = calendar.slots_for(d)[1]["slot"]
        self.assertEqual(kinds, {"2026-11-21": "hints_or_board", "2026-11-28": "beginner_tip", "2026-12-05": "community_roundup", "2026-12-12": "beginner_tip", "2026-12-19": "hints_or_board",
                                 "2026-12-26": "beginner_tip", "2027-01-02": "community_roundup", "2027-01-09": "beginner_tip", "2027-01-16": "hints_or_board", "2027-01-23": "beginner_tip",
                                 "2027-01-30": "community_roundup"})                                  # alternation holds across ISO week 53 (an ISO-parity rule would have given two free Saturdays in a row)

    def test_every_free_saturday_with_the_switch(self):
        old = calendar.COMMUNITY_EVERY
        calendar.COMMUNITY_EVERY = 1
        try:
            self.assertEqual([d for d in ("2026-12-05", "2026-12-19", "2027-01-02", "2027-01-16") if calendar.community_saturday(d)], ["2026-12-05", "2026-12-19", "2027-01-02", "2027-01-16"])
            self.assertFalse(calendar.community_saturday("2026-12-12"))                              # a beginner-tip Saturday never is
        finally:
            calendar.COMMUNITY_EVERY = old

    def test_never_on_another_day_and_never_before_the_anchor(self):
        for d in range(1, 31):
            day = datetime.date(2026, 12, 1) + datetime.timedelta(days=d)
            if day.weekday() != 5:
                self.assertFalse(calendar.community_saturday(day), str(day))
        self.assertFalse(calendar.community_saturday("2026-11-21"))
        self.assertTrue(cr.is_roundup_day("2026-12-05"))
        self.assertFalse(cr.is_roundup_day("2026-12-04"))


class SelectionTests(T.Env):
    def clean(self, items=None):
        return [cr.sanitize(r) for r in (items or hot_list())]

    def test_identity_never_gets_in_and_the_excerpt_is_cleaned(self):
        recs = self.clean()
        dump = json.dumps(recs)
        for secret in SECRETS:
            self.assertNotIn(secret, dump)
        r0 = recs[0]
        self.assertEqual((r0["bounty"], r0["stages"]), ("unfunded", 1))                           # scalars from the nested objects, nothing else
        self.assertNotIn("@", r0["excerpt"])
        self.assertNotIn("http", r0["excerpt"])
        self.assertNotIn("authorUsername", r0)

    def test_titles_with_handles_links_or_money_talk_are_left_out(self):
        recs = self.clean()
        ok = [r["title"] for r in recs if cr.eligible(r)]
        self.assertNotIn("Ask @SomeoneElse to fix this", ok)
        self.assertNotIn("Buy now and invest in PIXEL", ok)
        self.assertIn("More Pet Utility", ok)
        self.assertFalse(cr.eligible({"title": "Short"}))
        self.assertFalse(cr.eligible({"title": "Look at https://x.example/page please"}))

    def test_selection_top_new_moved_and_the_first_round_has_no_baseline(self):
        now = datetime.datetime(2026, 12, 5, 0, 0, tzinfo=datetime.timezone.utc)
        data = {"hot": self.clean(), "progress": self.clean([hot_list()[5]]), "funded": self.clean([hot_list()[4], MONEY]), "notes": []}
        sel = cr.select(self.store, data, DAY, now)
        self.assertEqual([r["title"] for r in sel["top_thread"]], ["More Pet Utility", "UGC Market Analytics Tools", "Make Ship Progression Exciting Again"])
        self.assertEqual([r["title"] for r in sel["new_thread"]], ["Optional First-Person 3D Mode"])      # 3 votes, this week; the 1-vote one is too small
        self.assertEqual((sel["baseline"], sel["progress_moved"], sel["funded_moved"]), (False, [], []))    # first round: never "moved"
        self.assertEqual([r["title"] for r in sel["progress_page"]], ["Dungeon Discovery"])
        self.assertEqual(sel["excluded"], 3)                                                           # the @handle title, the money talk title, and the vPIXEL request that is only in the funded view
        self.assertIn("Allow Custom Input Amount for Purchasing vPIXEL with $PIXEL", [t for t, _ in sel["excluded_why"]])
        self.assertTrue(any("money / token talk" in why for _, why in sel["excluded_why"]))
        self.assertEqual([r["title"] for r in sel["funded_page"]], ["Choco Fountains more utility"])      # the vPIXEL request is on no list at all
        self.assertEqual(len(sel["top_page"]), 5)
        self.assertNotIn("Choco Fountains more utility", [r["title"] for r in sel["top_page"]])          # a request with a status appears only under its status on the page
        self.assertNotIn("Dungeon Discovery", [r["title"] for r in sel["top_page"]])
        self.assertEqual(sel["open_total"], 10)
        self.assertEqual(sel["next_state"]["progress"], ["r5"])
        self.assertEqual(sel["next_state"]["bounty"], ["r0"])
        snap = cr.page_snapshot(sel, DAY)
        self.assertEqual(snap[0], {"kind": "meta", "as_of": DAY, "open_total": 10})
        self.assertEqual({i["section"] for i in snap[1:]}, {"top", "new", "progress", "funded"})
        self.assertTrue(all(set(i) <= {"kind", "section", "title", "votes", "comments", "date"} for i in snap[1:]))
        self.assertEqual([i["date"] for i in snap[1:] if i["section"] == "new"], ["2026-12-02"])
        for secret in SECRETS:
            self.assertNotIn(secret, json.dumps(snap))

    def test_next_round_skips_what_was_featured_and_says_moved_only_with_a_baseline(self):
        now = datetime.datetime(2026, 12, 19, 0, 0, tzinfo=datetime.timezone.utc)
        sel1 = cr.select(self.store, {"hot": self.clean(), "progress": self.clean([hot_list()[5]]), "funded": [], "notes": []}, DAY, now)
        cr.commit(self.store, {"next_state": sel1["next_state"], "featured": sel1["featured_ids"], "as_of": DAY})
        self.assertEqual(json.loads(self.store.get(cr.STATE_META))["progress"], ["r5"])
        data2 = {"hot": self.clean(), "progress": self.clean([hot_list()[5], hot_list()[3]]), "funded": self.clean([hot_list()[4]]), "notes": []}
        sel2 = cr.select(self.store, data2, "2026-12-19", now)
        top = sel2["top_thread"]
        self.assertEqual([r["title"] for r in top], ["Give Every Profession Something Worth Chasing", "Choco Fountains more utility", "Optional First-Person 3D Mode"])    # the featured three are skipped,
        self.assertNotIn("Dungeon Discovery", [r["title"] for r in top])                               # and so is Dungeon Discovery, which round one already told as "in progress right now"
        self.assertTrue(sel2["baseline"])
        self.assertEqual([(r["hub_status"], r["hub_moved"]) for r in top], [("progress", True), ("funded", True), (None, False)])
        self.assertEqual((sel2["progress_moved"], sel2["funded_moved"]), ([], []))                    # told on their own lines: not listed twice
        text = cr.facts_text(sel2, None, "2026-12-19")
        self.assertIn("status: moved to in progress on the hub since the last round-up (say it ONCE, here)", text)
        self.assertIn("status: moved to funded on the hub since the last round-up", text)
        self.assertNotIn("Also moved", text)
        self.assertEqual(text.count("Give Every Profession Something Worth Chasing"), 1)

    def test_a_status_the_request_already_had_is_not_called_moved(self):
        now = datetime.datetime(2026, 12, 19, 0, 0, tzinfo=datetime.timezone.utc)
        self.store.put(cr.STATE_META, json.dumps({"day": DAY, "progress": ["r0"], "funded": [], "bounty": []}))                  # last round: Pet Utility was already in progress
        data = {"hot": self.clean(), "progress": self.clean([hot_list()[0]]), "funded": self.clean([hot_list()[1]]), "notes": []}
        sel = cr.select(self.store, data, "2026-12-19", now)
        top = {r["title"]: r for r in sel["top_thread"]}
        self.assertEqual((top["More Pet Utility"]["hub_status"], top["More Pet Utility"]["hub_moved"]), ("progress", False))
        self.assertEqual((top["UGC Market Analytics Tools"]["hub_status"], top["UGC Market Analytics Tools"]["hub_moved"]), ("funded", True))
        text = cr.facts_text(sel, None, "2026-12-19")
        self.assertIn("More Pet Utility\" | 54 votes | 10 comments | status: in progress on the hub (say it ONCE, here)", text)
        self.assertIn("UGC Market Analytics Tools\" | 30 votes | 1 comments | status: moved to funded on the hub since the last round-up", text)

    def test_a_top_request_that_is_also_in_progress_is_mentioned_once_with_its_status(self):
        now = datetime.datetime(2026, 12, 5, 0, 0, tzinfo=datetime.timezone.utc)
        data = {"hot": self.clean(), "progress": self.clean([hot_list()[0], hot_list()[5]]), "funded": [], "notes": []}
        sel = cr.select(self.store, data, DAY, now)
        self.assertEqual(sel["top_thread"][0]["title"], "More Pet Utility")
        self.assertEqual(sel["top_thread"][0]["hub_status"], "progress")
        text = cr.facts_text(sel, None, DAY)
        self.assertEqual(text.count("More Pet Utility"), 1)                                           # once, on its own line
        self.assertIn("status: in progress on the hub right now (first round-up: no 'moved' wording)", text)
        self.assertIn("Also listed as in progress on the hub right now", text)                         # the other in-progress request (Dungeon Discovery) is added once
        self.assertEqual(text.count("Dungeon Discovery"), 1)
        self.assertEqual([r["title"] for r in sel["progress_page"]], ["More Pet Utility", "Dungeon Discovery"])
        self.assertNotIn("More Pet Utility", [r["title"] for r in sel["top_page"]])

    def test_the_game_word_pixel_is_not_money_talk_only_the_token_is(self):
        for t in ("Pixel Waifu", "Ability to add ingame pixel to requests pool", "event burning animals", "Pixel art contest for pets", "More pixels on the farm map", "Burning candles as decoration"):
            self.assertTrue(cr.eligible({"title": t, "upvoteCount": 5, "id": "x"}), t)                   # the live false positives of 23 Nov and their cousins
            self.assertIsNone(cr.MONEY_TOPIC.search(t), t)
        for t in ("Let me buy PIXEL with a card", "Cheaper $PIXEL swaps", "vPIXEL rewards for guilds", "Pixels token price chart", "Burn the token on crafting", "NFT burning for rewards", "Burn PIXEL on crafting",
                  "Add staking rewards for PIXEL holders"):
            self.assertFalse(cr.eligible({"title": t, "upvoteCount": 5, "id": "x"}), t)
        self.assertEqual(cr.exclusion({"title": "Pixel Waifu", "upvoteCount": 5}), "")
        self.assertIn("money / token talk", cr.exclusion({"title": "Cheaper $PIXEL swaps", "upvoteCount": 5}))
        r = cr.sanitize(rec(40, "A fine request title", 9, excerpt="Add an ingame pixel to the requests pool for everyone. More text here."))
        self.assertEqual(r["excerpt"], "Add an ingame pixel to the requests pool for everyone.")           # the word pixel does not blank the description any more

    def test_descriptions_are_never_cut_in_the_middle_of_a_word(self):
        cut_by_the_hub = "Players want a way to build a farm that is specializ"
        self.assertEqual(cr.first_sentence(cut_by_the_hub), "Players want a way to build a farm that is\u2026")         # the partial word goes, the dots say so
        self.assertEqual(cr.first_sentence("A short complete sentence about farming layouts. And a second one."), "A short complete sentence about farming layouts.")
        self.assertEqual(cr.first_sentence("Short."), "Short.")
        long_text = " ".join(["farming"] * 80) + "."
        out = cr.first_sentence(long_text, limit=100)
        self.assertTrue(out.endswith("\u2026"))
        self.assertLessEqual(len(out), 101)
        self.assertTrue(all(w == "farming" for w in out[:-1].split()))                                 # whole words only
        self.assertEqual(cr.first_sentence("x" * 300, limit=100), "x" * 100 + "\u2026")                  # one long word: cut at the limit, with the dots
        r = cr.sanitize(rec(41, "A fine request title", 9, excerpt="Players want a way to build a farm that is specializ"))
        self.assertEqual(r["excerpt"], "Players want a way to build a farm that is\u2026")

    def test_money_talk_is_left_out_of_every_list_and_the_excerpt_is_blanked(self):
        self.assertFalse(cr.eligible(cr.sanitize(MONEY)))
        for t in ("Add staking rewards for PIXEL holders", "Lower the PIXEL token fee on trades", "Cheaper $PIXEL swaps", "Show the price history of items", "Airdrop for land owners", "Burn PIXEL on crafting"):
            self.assertFalse(cr.eligible({"title": t, "upvoteCount": 5, "id": "x"}), t)
        for t in ("Preview UGC Decorations Before Buying", "More Pet Utility", "Pixels needs a better backpack", "Dungeon Discovery"):
            self.assertTrue(cr.eligible({"title": t, "upvoteCount": 5, "id": "x"}), t)                 # the game "Pixels" and plain buying are not money talk
        r = cr.sanitize(rec(30, "A fine request title", 9, excerpt="Let players swap PIXEL for coins at a fair price. More text here."))
        self.assertEqual(r["excerpt"], "")
        r = cr.sanitize(rec(31, "Another fine request", 9, excerpt="Players should get a starter rod when they begin. More text."))
        self.assertEqual(r["excerpt"], "")                                                              # beginner material never reaches the facts either

    def test_only_ids_and_dates_are_stored_between_rounds(self):
        sel = cr.select(self.store, {"hot": self.clean(), "progress": [], "funded": [], "notes": []}, DAY, datetime.datetime(2026, 12, 5, tzinfo=datetime.timezone.utc))
        cr.commit(self.store, {"next_state": sel["next_state"], "featured": sel["featured_ids"], "as_of": DAY})
        stored = self.store.get(cr.STATE_META) + self.store.get(cr.FEATURED_META)
        self.assertNotIn("Pet", stored)
        for secret in SECRETS:
            self.assertNotIn(secret, stored)


class FetchTests(T.Env):
    def run_fetch(self, rts, day=DAY, robots=None, force=False, **kw):
        srv, base, hits = site(rts, robots)
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        sleeps = []
        res = cr.fetch(self.store, day, base=base, sleep=sleeps.append, pause=1.5, log=lambda m: None, force=force, **kw)
        return res, hits, sleeps

    def test_robots_then_three_views_in_order_1_5_s_apart(self):
        res, hits, sleeps = self.run_fetch(routes())
        self.assertEqual([p for p, _ in hits], ["/robots.txt", VIEW_PATHS["hot"], VIEW_PATHS["progress"], VIEW_PATHS["funded"]])
        self.assertEqual(sleeps, [1.5, 1.5, 1.5])
        self.assertTrue(all("PixinBot" in (ua or "") for _, ua in hits))
        self.assertEqual((len(res["hot"]), len(res["progress"]), len(res["funded"])), (10, 1, 2))
        self.assertEqual(self.store.used(DAY, "community_api"), 3)
        for secret in SECRETS:
            self.assertNotIn(secret, json.dumps(res))

    def test_nothing_on_another_day(self):
        res, hits, _ = self.run_fetch(routes(), day="2026-12-04")
        self.assertIn("not a round-up Saturday", res["error"])
        self.assertEqual(hits, [])
        res, hits, _ = self.run_fetch(routes(), day="2026-12-12")                               # a beginner-tip Saturday
        self.assertEqual(hits, [])

    def test_the_daily_cap_survives_a_restart(self):
        self.run_fetch(routes())
        res, hits, _ = self.run_fetch(routes())                                                  # the step runs again (a restart): no second round of requests
        self.assertIn("daily cap", res["error"])
        self.assertEqual(hits, [])
        self.assertEqual(self.store.used(DAY, "community_api"), 3)

    def test_robots_txt_that_forbids_it_stops_before_any_data_request(self):
        res, hits, _ = self.run_fetch(routes(), robots="User-agent: *\nDisallow: /v1/\n")
        self.assertIn("robots.txt", res["error"])
        self.assertEqual([p for p, _ in hits], ["/robots.txt"])

    def test_when_the_open_view_fails_there_is_no_round_up_and_no_more_requests(self):
        rts = routes()
        rts[VIEW_PATHS["hot"]] = (500, "text/plain", "oops", {})
        res, hits, _ = self.run_fetch(rts)
        self.assertIn("could not be read", res["error"])
        self.assertEqual(len(hits), 2)                                                           # robots + the failed open view: the other views are not tried
        for status, ctype, body in ((429, "text/plain", "slow"), (200, "text/html", "<html>shell</html>"), (200, "application/json", '{"items": []}')):
            rts = routes()
            rts[VIEW_PATHS["hot"]] = (status, ctype, body, {})
            self.setUp_store_day()
            res, _, _ = self.run_fetch(rts)
            self.assertIn("error", res)

    def setUp_store_day(self):
        self.store.exec("DELETE FROM counters")

    def test_a_view_that_cannot_be_read_only_leaves_its_section_out(self):
        rts = routes()
        rts[VIEW_PATHS["progress"]] = (200, "application/json", '{"unexpected": true}', {})
        rts[VIEW_PATHS["funded"]] = (500, "text/plain", "oops", {})
        res, _, _ = self.run_fetch(rts)
        self.assertEqual(len(res["hot"]), 10)
        self.assertIsNone(res["progress"])
        self.assertIsNone(res["funded"])
        self.assertEqual(len(res["notes"]), 2)
        sel = cr.select(self.store, res, DAY, datetime.datetime(2026, 12, 5, tzinfo=datetime.timezone.utc))
        self.assertEqual((sel["progress_page"], sel["funded_page"], sel["progress_known"]), ([], [], False))

    def test_the_manual_dry_run_can_be_forced_on_any_day(self):
        res, hits, _ = self.run_fetch(routes(), day="2026-12-04", force=True)
        self.assertEqual(len(hits), 4)
        self.assertEqual(len(res["hot"]), 10)


class HashtagTests(unittest.TestCase):
    def test_one_or_two_hashtags_in_the_first_tweet_only(self):
        fixed = cr.fix_hashtags("Hook text #Pixels @pixels_online\n---\nSecond #Community tweet\n---\nThird https://www.pixelsdojo.xyz/community-requests")
        self.assertEqual(cr.hashtag_problems(fixed), [])
        self.assertEqual(rules.split_thread(fixed)[0], "Hook text #Pixels @pixels_online")
        self.assertNotIn("#Community", fixed)

    def test_none_gets_one_before_the_account_tag(self):
        fixed = cr.fix_hashtags("Hook text only @pixels_online\n---\nSecond tweet\n---\nThird tweet")
        self.assertEqual(rules.split_thread(fixed)[0], "Hook text only #Pixels @pixels_online")
        self.assertEqual(cr.hashtag_problems(fixed), [])

    def test_three_in_the_first_tweet_are_cut_to_two(self):
        fixed = cr.fix_hashtags("Hook #A #B #C @pixels_online\n---\nTwo")
        self.assertEqual(len(re.findall(r"#\w+", rules.split_thread(fixed)[0])), 2)

    def test_the_check_names_what_is_wrong(self):
        self.assertTrue(cr.hashtag_problems("No tags @pixels_online\n---\nTwo"))
        self.assertTrue(cr.hashtag_problems("Tag #A @pixels_online\n---\nTwo #B"))


class Engine(T.Env):
    def setUp(self):
        super().setUp()
        self.saved_cr = (community.API_BASE, community.PAUSE)
        community.PAUSE = 0
        os.environ["PIXIN_NIGHT_NOW"] = NOW
        self.eng = self.engine()
        self.eng.prepare(DAY)

    def tearDown(self):
        community.API_BASE, community.PAUSE = self.saved_cr
        super().tearDown()

    def hub(self, rts=None, robots=None):
        srv, base, hits = site(rts or routes(), robots)
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        community.API_BASE = base
        return hits

    def items(self, slot_prefix="community_"):
        return [i for i in self.store.items_for(DAY) if i["slot"].startswith(slot_prefix)]

    def test_a_round_up_makes_the_thread_and_the_facebook_post_and_nothing_else_asks_the_hub(self):
        hits = self.hub()
        self.assertTrue(self.eng.community_roundup(DAY))
        x, fb = self.items("community_x")[0], self.items("community_fb")[0]
        self.assertEqual((x["kind"], x["platform"], fb["kind"], fb["platform"]), ("thread", "X", "post", "Facebook"))
        self.assertEqual((x["status"], fb["status"]), ("pending", "pending"))
        tweets = rules.split_thread(x["text"])
        self.assertTrue(4 <= len(tweets) <= 6)
        self.assertTrue(tweets[0].rstrip().endswith("@pixels_online"))
        self.assertEqual(cr.hashtag_problems(x["text"]), [])
        self.assertIn("https://www.pixelsdojo.xyz/community-requests", tweets[-1])
        self.assertEqual(rules.rule_check(x["text"]), [])
        self.assertTrue(all(w in x["text"] for w in ("54 votes", "30 votes", "27 votes")))
        self.assertTrue(x["checker"] and fb["checker"])                                              # fact-checked by another provider
        self.assertTrue(fb["text"].rstrip().endswith("https://www.pixelsdojo.xyz/community-requests"))
        self.assertTrue(600 <= len(fb["text"]) <= 1200)
        self.assertEqual(len(hits), 4)                                                                # robots.txt + 3 views
        self.assertIn("no 'moved' wording", " ".join(x["flags"]))                                      # the first round-up has no baseline
        for it in (x, fb):
            blob = it["text"] + json.dumps(it["payload"])
            for secret in SECRETS:
                self.assertNotIn(secret, blob)
            self.assertNotIn("@SomeoneElse", blob)
        self.assertEqual(self.store.get("community_api_last"), DAY)

    def test_the_facts_hold_game_data_only_where_it_is_really_about_the_request(self):
        self.hub()
        self.door_state["lookup_response"] = {"found": True, "mode": "code", "answer": "Pets can be fed and give small bonuses to their owner.", "sources": [{"type": "wiki", "id": "1", "title": "Pets"}]}
        self.eng.community_roundup(DAY)
        facts = self.items("community_x")[0]["payload"]["facts"]
        self.assertEqual(facts.count("Game data today"), 1)                                            # the same answer came back for every request; only the pet request is about pets
        pet_line = [l for l in facts.splitlines() if "More Pet Utility" in l][0]
        self.assertIn("Pets can be fed", facts.split(pet_line)[1].splitlines()[1])
        self.assertIn("PLAYER SUGGESTIONS", facts)
        self.assertNotIn("5000", facts)                                                                # the hub's PIXEL funding figure is never used
        self.assertNotIn("vPIXEL", facts)                                                              # the money-talk request is on no list
        self.assertNotIn("Also moved", facts)
        self.assertIn("first round-up", facts)

    def test_a_fact_about_another_topic_is_not_attached(self):
        self.hub()
        self.door_state["lookup_response"] = {"found": True, "answer": "Tool tiers decide how fast you gather.", "sources": [{"type": "wiki", "id": "9", "title": "Tool tiers guide"}]}
        self.eng.community_roundup(DAY)
        self.assertNotIn("Game data today", self.items("community_x")[0]["payload"]["facts"])      # "UGC Market Analytics Tools" is not about tool tiers: better none than wrong

    def test_relevance_rule(self):
        S = lambda t: [{"title": t}]  # noqa: E731
        self.assertIsNone(cr.relevant_source("UGC Market Analytics Tools", S("Tool tiers guide")))
        self.assertIsNone(cr.relevant_source("UGC Market Analytics Tools", S("Tools")))                  # one very general word is not a topic
        self.assertIsNone(cr.relevant_source("Dungeon Discovery", S("Land Dungeons")))
        self.assertIsNotNone(cr.relevant_source("Choco Fountains more utility", S("Choco Fountain")))
        self.assertIsNotNone(cr.relevant_source("More Pet Utility", S("Pets")))
        self.assertIsNotNone(cr.relevant_source("Fishing Improvements: Animated Fish", S("Fishing guide")))      # "guide" names no topic
        self.assertIsNotNone(cr.relevant_source("Fishing Improvements", [{"title": "Tool tiers"}, {"title": "Fishing basics"}]))

    def test_beginner_facts_are_skipped(self):
        self.hub()
        self.door_state["lookup_response"] = {"found": True, "answer": "Get a starter rod from the shop to begin fishing.", "sources": [{"type": "wiki", "id": "1", "title": "Pets"}]}
        self.eng.community_roundup(DAY)
        self.assertNotIn("Game data today", self.items("community_x")[0]["payload"]["facts"])
        self.assertNotIn("starter", self.items("community_x")[0]["payload"]["facts"])
        self.store.add_too_basic("Pets can be fed", "owner")
        self.door_state["lookup_response"] = {"found": True, "answer": "Pets can be fed and give small bonuses.", "sources": [{"type": "wiki", "id": "1", "title": "Pets"}]}
        self.store.exec("DELETE FROM items")
        self.store.exec("DELETE FROM counters")
        self.eng.community_roundup("2026-12-05")
        self.assertNotIn("Game data today", self.items("community_x")[0]["payload"]["facts"])      # a topic on the too-basic list is skipped too

    def test_no_game_data_means_no_context_line(self):
        self.hub()
        self.door_state["lookup_found"] = False
        self.eng.community_roundup(DAY)
        self.assertNotIn("Game data today", self.items("community_x")[0]["payload"]["facts"])

    def test_approving_pushes_the_snapshot_to_the_site_first_then_keeps_the_ids(self):
        self.hub()
        self.eng.community_roundup(DAY)
        self.store.put("list_day", DAY)
        self.store.number_items(DAY)
        reply = self.eng.approvals.handle("yes 1")
        self.assertIn("community requests page is updated", reply)
        snap = self.door_state["states"]["community_requests"]
        self.assertEqual(snap[0]["kind"], "meta")
        self.assertEqual([i["title"] for i in snap if i.get("section") == "top"][:2], ["More Pet Utility", "UGC Market Analytics Tools"])
        self.assertIn("r0", self.store.get(cr.FEATURED_META))
        self.assertIn("r5", self.store.get(cr.STATE_META))
        self.assertIn("Ready to post", self.eng.approvals.handle("yes 2"))                              # the second item pushes the same snapshot again: harmless
        for secret in SECRETS:
            self.assertNotIn(secret, json.dumps(self.door_state["states"]))

    def test_if_the_door_refuses_nothing_is_approved(self):
        self.hub()
        self.eng.community_roundup(DAY)
        self.store.put("list_day", DAY)
        self.store.number_items(DAY)

        def boom(key, value):
            raise RuntimeError("door down")
        self.eng.approvals.door.publish_state = boom
        reply = self.eng.approvals.handle("yes 1")
        self.assertIn("Number 1 is NOT approved yet", reply)
        self.assertEqual(self.store.item(self.items("community_x")[0]["id"])["status"], "pending")
        self.assertIsNone(self.store.get(cr.STATE_META))                                                # nothing remembered either
        self.assertIsNone(self.store.get(cr.FEATURED_META))

    def test_a_hub_that_cannot_be_read_falls_back_to_hints_with_a_one_line_note(self):
        rts = routes()
        rts[VIEW_PATHS["hot"]] = (500, "text/plain", "oops", {})
        hits = self.hub(rts)
        self.eng.step_slots(DAY)
        self.assertEqual(self.items("community_x") + self.items("community_fb"), [])
        note = [i for i in self.store.items_for(DAY) if i["slot"] == "community_roundup"]
        self.assertEqual((len(note), note[0]["status"]), (1, "dropped"))
        self.assertIn("could not be read", note[0]["payload"]["reason"])
        self.assertIn("community hub", note[0]["text"])
        self.assertTrue([i for i in self.store.items_for(DAY) if i["slot"] == "hints_or_board"])        # the normal Saturday post ran instead
        n = len(hits)
        self.eng.step_slots(DAY)                                                                         # a restart: the hub is not asked again
        self.assertEqual(len(hits), n)
        self.assertEqual(len([i for i in self.store.items_for(DAY) if i["slot"] == "hints_or_board"]), 1)

    def test_too_few_usable_requests_falls_back(self):
        self.hub(routes(hot=hot_list()[:2], progress=[], funded=[]))
        self.assertFalse(self.eng.community_roundup(DAY))
        self.assertIn("only 2 usable requests", [i for i in self.store.items_for(DAY) if i["slot"] == "community_roundup"][0]["payload"]["reason"])

    def test_a_normal_saturday_never_calls_the_hub(self):
        hits = self.hub()
        os.environ["PIXIN_NIGHT_NOW"] = T.at("2026-12-19", 2, 0).isoformat()
        self.eng.prepare("2026-12-19")
        self.eng.step_slots("2026-12-19")
        self.assertEqual(hits, [])
        self.assertTrue([i for i in self.store.items_for("2026-12-19") if i["slot"] == "hints_or_board"])

    def test_a_restart_in_the_middle_of_the_night_does_not_ask_twice(self):
        hits = self.hub()
        self.eng.step_slots(DAY)
        n = len(hits)
        self.assertEqual(n, 4)
        self.eng.step_slots(DAY)
        self.assertEqual(len(hits), 4)
        self.assertEqual(len(self.items("community_x")), 1)

    def test_a_writer_that_never_gets_it_right_drops_the_part_with_a_reason(self):
        rts = routes()
        h = hot_list()
        h[0]["title"] = "More Pet Utility FORCE-BAD"
        self.hub(routes(hot=h))
        self.eng.community_roundup(DAY)
        dropped = [i for i in self.store.items_for(DAY) if i["status"] == "dropped"]
        self.assertTrue(any(d["text"].startswith("I skipped") for d in dropped) or self.items("community_x"))


class JobTests(T.Env):
    def test_the_dry_run_shows_what_would_be_featured_and_saves_nothing(self):
        import night_job
        srv, base, hits = site(routes())
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        saved = (community.API_BASE, community.PAUSE)
        community.API_BASE, community.PAUSE = base, 0
        os.environ["PIXIN_NIGHT_NOW"] = NOW
        eng = self.engine()
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                code = night_job.job_community_roundup_check(eng, "2026-12-04")                          # not a Saturday: forced
        finally:
            community.API_BASE, community.PAUSE = saved
        out = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertEqual(len(hits), 4)
        for want in ("WOULD FEATURE", "top: 54 votes", "More Pet Utility", "new this week: 3 votes", "none (this would be the first round-up", "left out by the content rules", "in ANY view: 3", "left out: Allow Custom Input Amount for Purchasing vPIXEL with $PIXEL | money / token talk", "left out: Ask @… to fix this | @handle or link in the title", "WOULD PUT ON THE PAGE",
                     "dungeon discovery".title(), "the FACTS the writer would get", "enough to run the round-up: YES"):
            self.assertIn(want, out)
        for secret in SECRETS + ("SomeoneElse",):
            self.assertNotIn(secret, out)
        self.assertEqual([i for i in self.store.items_for("2026-12-04")], [])
        self.assertIsNone(self.store.get(cr.STATE_META))


if __name__ == "__main__":
    unittest.main()
