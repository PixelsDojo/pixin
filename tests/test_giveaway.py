"""P3a-2 release 2: the monthly X giveaway. Reminder a week ahead, the announcement post with the entry rules (draft for approval), the owner's result in Telegram
(winner @handle / runnerup @handle) and the winner post (draft for approval). Pixin never picks a winner. Data shaped for P5 (entries + draws)."""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import giveaways, ready, rules, telegram  # noqa: E402

P = telegram.parse_reply


class ParseTests(T.unittest.TestCase):
    def test_the_giveaway_commands(self):
        self.assertEqual(P("giveaway 2026-12-12"), ("giveaway", "2026-12-12"))
        self.assertEqual(P("giveaway"), ("giveaway_status",))
        self.assertEqual(P("giveaway prize: a Pixels Land NFT"), ("giveaway_prize", "a Pixels Land NFT"))
        self.assertEqual(P("giveaway runnerups: 500 coins each for two players"), ("giveaway_runner", "500 coins each for two players"))
        self.assertEqual(P("giveaway runner-up prizes 500 coins"), ("giveaway_runner", "500 coins"))
        self.assertEqual(P("giveaway ends 2026-12-19"), ("giveaway_end", "2026-12-19"))
        self.assertEqual(P("giveaway post"), ("giveaway_post",))
        self.assertEqual(P("giveaway winners"), ("giveaway_winners",))
        self.assertEqual(P("winner @FarmQueen"), ("winner", ["FarmQueen"]))
        self.assertEqual(P("winner farmqueen"), ("winner", ["farmqueen"]))
        self.assertEqual(P("Runner-up @a, @b"), ("runnerup", ["a", "b"]))
        self.assertEqual(P("runnerups @a @b"), ("runnerup", ["a", "b"]))
        self.assertEqual(P("winner remove @a"), ("winner_remove", ["a"]))

    def test_prose_is_not_a_handle(self):
        for t in ("winner @a won big", "winner a b", "winner", "runnerup", "winner @", "winner @toolonghandle_over_15"):
            self.assertEqual(P(t), ("unknown",), t)


class Giveaway(T.Env):
    DAY = "2026-11-16"
    G = "2026-11-23"                    # a week ahead of DAY

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 2, 40).isoformat()
        self.eng = self.engine()
        self.eng.prepare(self.DAY)
        self.a = self.eng.approvals

    def say(self, text):
        return self.a.handle(text)

    def items(self, slot=None):
        return [i for i in self.store.items_for(self.DAY) if slot is None or i["slot"].startswith(slot)]

    def setup_giveaway(self, prize=True):
        self.say("giveaway " + self.G)
        if prize:
            self.say("giveaway prize: a Pixels Land NFT")
            self.say("giveaway runnerups: 500 coins each for two players")

    # ---- the data the owner gives ----
    def test_date_prize_runnerups_end_and_status(self):
        r = self.say("giveaway " + self.G)
        self.assertIn("Monday 23 Nov", r)
        self.assertIn("giveaway prize:", r)
        self.assertIn("Prize saved: a Pixels Land NFT", self.say("giveaway prize: a Pixels Land NFT"))
        self.assertIn("saved: 500 coins", self.say("giveaway runnerups: 500 coins each for two players"))
        self.assertIn("ends Mon 30 Nov", self.say("giveaway ends 2026-11-30"))
        st = self.say("giveaway")
        for want in ("Mon 23 Nov", "ends Mon 30 Nov", "a Pixels Land NFT", "500 coins each for two players", "like this post", "follow @pixelsdojo", "I never pick", "not told yet"):
            self.assertIn(want, st)
        self.assertIn("removed", self.say("giveaway runnerups: none"))
        self.assertEqual(self.store.giveaways()[0]["runner_prizes"], "")

    def test_nothing_works_before_the_date_is_known(self):
        self.assertIn("giveaway 2026-12-12", self.say("giveaway prize: an NFT"))
        self.assertIn("giveaway 2026-12-12", self.say("winner @a"))
        self.assertIn("No giveaway is set up", self.say("giveaway"))

    # ---- the reminder ----
    def test_reminder_a_week_ahead_once_and_asks_for_the_prize(self):
        self.say("giveaway " + self.G)
        self.eng.giveaway(self.DAY)
        self.eng.giveaway(self.DAY)
        g = [i for i in self.items() if i["kind"] == "giveaway"]
        self.assertEqual(len(g), 1)
        self.assertIn("a week away", g[0]["text"])
        self.assertIn("giveaway prize:", g[0]["text"])
        self.assertEqual(self.items("giveaway_post"), [])                                   # no prize, no post

    def test_a_date_given_late_is_reminded_too(self):
        self.say("giveaway 2026-11-19")
        self.eng.giveaway(self.DAY)
        self.assertIn("3 days away", [i for i in self.items() if i["kind"] == "giveaway"][0]["text"])

    def test_nothing_before_the_last_week(self):
        self.say("giveaway 2026-12-20")
        self.assertEqual(self.say("giveaway prize: an NFT")[:5], "Prize")
        self.eng.giveaway(self.DAY)
        self.assertEqual(self.items(), [])

    def test_next_months_date_is_asked_once_the_giveaway_is_old(self):
        self.say("giveaway 2026-11-20")
        self.eng.giveaway("2026-12-02")                                                     # 12 days later: still the current one, no question
        self.assertEqual([i for i in self.store.items_for("2026-12-02") if i["kind"] == "question"], [])
        self.eng.giveaway("2026-12-16")
        self.eng.giveaway("2027-01-02")                                                     # a new month, the old giveaway is over: ask
        q = [i for i in self.store.items_for("2027-01-02") if i["kind"] == "question"]
        self.assertEqual([i["topic"] for i in q], ["giveaway date"])

    # ---- the announcement post ----
    def test_the_post_is_drafted_with_the_prize_and_all_three_entry_steps_once(self):
        self.setup_giveaway()
        self.eng.giveaway(self.DAY)
        posts = self.items("giveaway_post")
        self.assertEqual(len(posts), 1)
        t = posts[0]["text"]
        self.assertEqual((posts[0]["kind"], posts[0]["status"]), ("post", "pending"))
        self.assertIn("Pixels Land NFT", t)
        self.assertIn("500 coins", t)
        for step in ("like this post", "tag a friend", "follow @pixelsdojo"):
            self.assertIn(step, t)
        first = rules.split_thread(t)[0]
        self.assertIn("@pixels_online", first)
        self.assertTrue(t.rstrip().endswith("use code: DOJO"), t)
        self.assertIn("picked at random", t)
        self.assertEqual(rules.rule_check(t), [])
        self.assertTrue(posts[0]["checker"])                                                # the checker ran (another provider)
        self.eng.giveaway(self.DAY)
        self.assertEqual(len(self.items("giveaway_post")), 1)                               # not again tonight
        self.store.set_status(posts[0]["id"], "rejected")
        self.eng.giveaway("2026-11-17")
        self.assertEqual(len([i for i in self.store.all("SELECT id FROM items WHERE slot LIKE 'giveaway_post%'")]), 1)   # a rejected one is only remade on command

    def test_the_post_is_not_drafted_without_a_prize_or_more_than_a_week_early(self):
        self.setup_giveaway(prize=False)
        self.eng.giveaway(self.DAY)
        self.assertEqual(self.items("giveaway_post"), [])
        self.say("giveaway prize: an NFT")
        self.eng.giveaway(self.DAY)
        self.assertEqual(len(self.items("giveaway_post")), 1)

    def test_a_first_draft_that_breaks_the_rules_is_rewritten(self):
        self.say("giveaway " + self.G)
        self.say("giveaway prize: a Pixels Land NFT GIVEAWAYBAD")
        self.say("giveaway runnerups: 500 coins each for two players")
        self.eng.giveaway(self.DAY)
        posts = self.items("giveaway_post")
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["status"], "pending")
        self.assertNotIn("buy now", posts[0]["text"])

    def test_giveaway_post_now_replaces_a_pending_draft_and_is_numbered(self):
        self.setup_giveaway()
        r = self.say("giveaway post")
        self.assertIn("Reply: yes 1", r)
        self.assertIn("Pixels Land NFT", r)
        self.say("giveaway post")
        self.assertEqual(len(self.items("giveaway_post")), 1)                               # replaced, not doubled
        out = self.say("yes 1")
        self.assertIn("Ready to post", out)
        with open(ready.FILE, encoding="utf-8") as fh:
            self.assertIn("Pixels Land NFT", fh.read())
        self.assertIn("already approved", self.say("giveaway post"))

    def test_giveaway_post_now_needs_a_date_and_a_prize(self):
        self.assertIn("giveaway date", self.say("giveaway post").lower().replace("tell me first: giveaway 2026-12-12", "giveaway date"))
        self.say("giveaway " + self.G)
        self.assertIn("prize first", self.say("giveaway post"))

    # ---- the result and the winner post ----
    def test_the_owner_tells_pixin_the_result_and_the_winner_post_tags_them(self):
        self.setup_giveaway()
        self.assertIn("Winner @FarmQueen saved", self.say("winner @FarmQueen"))
        self.assertIn("already have a winner", self.say("winner @Other"))
        r = self.say("runnerup @Builder_Bob @pixel_pal")
        self.assertIn("Runner-up @Builder_Bob saved", r)
        self.assertIn("Runner-up @pixel_pal saved", r)
        self.assertIn("already on the list", self.say("runnerup @pixel_pal"))
        st = self.say("giveaway")
        self.assertIn("winner @FarmQueen, runner-up 1 @Builder_Bob, runner-up 2 @pixel_pal", st)
        out = self.say("giveaway winners")
        self.assertIn("@FarmQueen", out)
        self.assertIn("@Builder_Bob", out)
        w = self.items("giveaway_winner")[0]
        first = rules.split_thread(w["text"])[0]
        self.assertFalse(first.lstrip().startswith("@"))
        self.assertIn("@pixels_online", first)
        self.assertTrue(w["text"].rstrip().endswith("use code: DOJO"), w["text"])
        for h in ("@FarmQueen", "@Builder_Bob", "@pixel_pal"):
            self.assertIn(h, w["text"])
        self.assertEqual(rules.unsupported_facts(w["text"], w["payload"]["facts"]), [])
        self.assertIn("Winner: @FarmQueen", w["payload"]["facts"])
        self.assertIn("2nd @Builder_Bob", w["payload"]["facts"])

    def test_the_night_drafts_the_winner_post_once(self):
        self.setup_giveaway()
        self.say("winner @FarmQueen")
        self.eng.giveaway(self.DAY)
        self.assertEqual(len(self.items("giveaway_winner")), 1)
        self.eng.giveaway(self.DAY)
        self.assertEqual(len(self.items("giveaway_winner")), 1)

    def test_a_winner_post_needs_the_prize_and_a_winner(self):
        self.say("giveaway " + self.G)
        self.say("winner @a")
        self.assertIn("prize first", self.say("giveaway winners"))
        self.say("giveaway prize: an NFT")
        self.say("winner remove @a")
        self.assertIn("winner first", self.say("giveaway winners"))
        self.assertIn("was not on the list", self.say("winner remove @zzz"))

    # ---- P5: the data is ready ----
    def test_the_tables_p5_will_use_exist_and_a_manual_draw_is_recorded(self):
        self.setup_giveaway()
        self.say("winner @FarmQueen")
        g = self.store.giveaways()[0]
        d = self.store.draw_for(g["n"], "manual")
        self.assertEqual((d["method"], d["status"], d["winners"]), ("manual", "recorded", [{"place": 1, "handle": "FarmQueen"}]))
        self.store.exec("INSERT INTO giveaway_entries (giveaway_n, handle, liked, tagged, follows, eligible, source, added) VALUES (?, 'x', 1, 1, 1, 1, 'p5', '2026-11-20')", (g["n"],))
        self.store.exec("INSERT INTO giveaway_draws (giveaway_n, method, seed, entrants, winners, status, created) VALUES (?, 'auto', 'seed1', 1, '[]', 'proposed', '2026-11-20')", (g["n"],))
        self.assertEqual(self.store.draw_for(g["n"], "auto")["status"], "proposed")
        self.assertEqual(self.store.draw_for(g["n"], "manual")["id"], d["id"])              # the owner's manual draw is not confused with the automatic one

    def test_giveaway_check_job_shows_the_state(self):
        import contextlib
        import io
        import night_job
        self.setup_giveaway()
        self.say("winner @FarmQueen")
        self.eng.giveaway(self.DAY)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            night_job.job_giveaway_check(self.eng, self.DAY)
        out = buf.getvalue()
        for want in ("Giveaway 1: 2026-11-23", "a Pixels Land NFT", "winner @FarmQueen", "giveaway_post_1", "giveaway_winner_1", "the current giveaway: 1 on 2026-11-23"):
            self.assertIn(want, out)
        self.assertIsNotNone(giveaways.current(self.store, datetime.date(2026, 11, 16)))


if __name__ == "__main__":
    T.unittest.main()
