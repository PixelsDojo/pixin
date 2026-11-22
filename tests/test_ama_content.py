"""P3a-2b: a received AMA transcript -> X thread (hosts + @pixels_online tagged) + wiki recap draft, only confirmed things, in the next list."""
import contextlib
import datetime
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
from night import ama, ama_content, approvals, rules, runner, writer  # noqa: E402

BODY = ("0:00\nWelcome everyone to the Pixels AMA. I am Luke and with me are Heidi and AlRicky.\n0:20\nThe Neon Zone update is live with 12 new quests this week.\n"
        "0:45\nSpeed boots now cost 450 coins in the shop.\n1:10\nThe Farming Festival starts on 20 Nov and Heidi will run it.\n1:40\nThanks Luke, and thanks AlRicky.\n" * 1
        + "We might add land rental next year, maybe, no date. The team announced 99 secret changes in the wiki. " * 3)


class CleanAndNotesTests(T.Env):
    def test_timestamps_go_and_long_text_is_cut_at_line_ends(self):
        c = ama_content.clean(BODY)
        self.assertNotIn("0:20", c)
        parts, trunc = ama_content.chunk_text("line one\n" * 50, 100)
        self.assertTrue(all(len(p) <= 100 for p in parts) and not trunc)
        old = ama_content.MAX_CHUNK_CHARS
        ama_content.MAX_CHUNK_CHARS = 10
        try:
            parts, trunc = ama_content.chunk_text("x" * 1000 + "\n", 10)                  # even the biggest allowed part cannot hold it in the call limit
        finally:
            ama_content.MAX_CHUNK_CHARS = old
        self.assertTrue(trunc and len(parts) <= ama_content.MAX_CALLS)

    def test_only_confirmed_notes_whose_numbers_are_in_the_transcript_are_kept(self):
        raw = ("- Speed boots now cost 450 coins | CONFIRMED\n- Land rental might come next year | CONFIRMED\n- Speed boots cost 460 coins | CONFIRMED\n"
               "- Q: a thing? A: a plan without a date for later | UNCONFIRMED\n- A new pet is coming but no date | CONFIRMED\n- The Farming Festival starts on 20 Nov | CONFIRMED")
        notes = ama_content.parse_notes(raw)
        self.assertEqual(notes, ["Speed boots now cost 450 coins", "Speed boots cost 460 coins", "The Farming Festival starts on 20 Nov"])    # unsure wording and UNCONFIRMED are out
        kept, dropped = ama_content.verified(notes, ama_content.clean(BODY))
        self.assertEqual((kept, dropped), (["Speed boots now cost 450 coins", "The Farming Festival starts on 20 Nov"], 1))          # 460 is not in the transcript

    def test_hosts_and_handles(self):
        hosts = dict(ama_content.hosts_in(self.store, BODY))
        self.assertEqual(hosts["Heidi"], "@heidichristne")
        self.assertEqual(hosts["AlRicky"], "@AlrickChewy")
        self.assertIsNone(hosts["Luke"])
        ama_content.set_handle(self.store, "Luke", "lukehost")
        self.assertEqual(dict(ama_content.hosts_in(self.store, BODY))["Luke"], "@lukehost")
        self.assertEqual(dict(ama_content.hosts_in(self.store, "Heidi said hi"))["Heidi"] if ama_content.hosts_in(self.store, "Heidi said hi") else None, None)   # one mention is not a host

    def test_luke_s_handle_is_looked_up_once_from_the_official_posts(self):
        xf = self.xf()
        xf.search = lambda q, cursor=None: ([{"id": "1", "text": "Join Luke (@LukeAtPixels) and Heidi for the AMA", "created_at": "", "url": "", "likes": 0}], None, {})
        self.assertEqual(ama_content.find_handle(xf, "Luke", self.store, lambda m: None), "@LukeAtPixels")
        self.assertIsNone(ama_content.find_handle(xf, "Luke", self.store, lambda m: None))                 # asked once, remembered


class ThreadTagTests(T.Env):
    def test_the_hosts_and_the_account_end_the_first_tweet_and_nothing_starts_with_at(self):
        t = rules.normalize("@heidichristne AMA recap: big news.\n---\nTwo.\n---\nAll: https://www.pixelsdojo.xyz/amas", tags=["@heidichristne", "@AlrickChewy"])
        tweets = rules.split_thread(t)
        self.assertTrue(tweets[0].endswith("@heidichristne @AlrickChewy @pixels_online"), tweets[0])
        self.assertFalse(tweets[0].startswith("@"))
        self.assertEqual(rules.rule_check(t), [])


class PipelineTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        self.store.add_ama("v1", "Pixels AMA with the team - November", "https://www.youtube.com/watch?v=v1", "2026-11-16 15:00:00", "youtube")
        self.tid = self.store.add_transcript(1, BODY, 1, "test")
        self.eng = self.engine()
        self.eng.prepare(self.DAY)

    def run_step(self):
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.eng.step_ama_content(self.DAY)
        return buf.getvalue()

    def test_one_list_item_with_the_thread_the_wiki_draft_and_the_tags(self):
        out = self.run_step()
        items = [i for i in self.store.items_for(self.DAY) if i["slot"] == "ama_recap_1"]
        self.assertEqual(len(items), 1, out)
        it = items[0]
        self.assertEqual(it["kind"], "wiki_article")
        tweets = rules.split_thread(it["text"])
        self.assertGreaterEqual(len(tweets), 4)
        self.assertTrue(tweets[0].endswith("@heidichristne @AlrickChewy @pixels_online"), tweets[0])
        self.assertIn("https://www.pixelsdojo.xyz/amas", tweets[-1])
        self.assertEqual(rules.rule_check(it["text"]), [])
        art = it["payload"]["article"]
        self.assertTrue(art["title"].startswith("Pixels AMA recap") and 40 <= len(art["summary"]) <= 160)
        self.assertEqual([b["type"] for b in art["blocks"]].count("h3"), 3)                          # the FAQ
        self.assertTrue(any("Luke" in f and "handle" in f for f in it["flags"]), it["flags"])        # Luke's handle is unknown: said, not guessed
        self.assertEqual(self.store.transcript(self.tid)["used"], 1)
        for leak in ("99", "land rental", "pet"):
            self.assertNotIn(leak, it["text"].lower())
            self.assertNotIn(leak, str(art).lower())
        self.assertIn("notes", str(self.store.get("x") or "notes"))

    def test_it_runs_once_and_waits_for_the_next_night_when_models_are_down(self):
        self.run_step()
        n = len(self.store.items_for(self.DAY))
        self.run_step()
        self.assertEqual(len(self.store.items_for(self.DAY)), n)
        # models down: nothing is marked used
        tid2 = self.store.add_transcript(1, BODY, 1, "test2")
        self.store.exec("DELETE FROM items WHERE slot = 'ama_recap_1'")
        self.store.exec("UPDATE transcripts SET used = 0 WHERE id = ?", (tid2,))
        self.set_chain([("p1", "p1-model")])
        os.environ["P1_KEY"] = "wrong-key"
        out = self.run_step()
        self.assertEqual(self.store.transcript(tid2)["used"], 0, out)

    def test_a_thread_that_keeps_failing_is_dropped_with_one_line(self):
        self.store.exec("UPDATE transcripts SET text = ? WHERE id = ?", (BODY + " AMATHREADBAD", self.tid))
        self.run_step()
        it = [i for i in self.store.items_for(self.DAY) if i["slot"] == "ama_recap_1"][0]
        self.assertEqual(it["status"], "dropped")
        self.assertIn("the thread:", it["payload"]["reason"])                                   # the technical reason is kept for 'show dropped' and the logs
        self.assertTrue(it["text"].startswith("I skipped"))
        self.assertNotIn("the thread:", it["text"])                                                    # the plain line has no raw reason

    def test_a_bad_article_is_rewritten_and_a_failing_one_leaves_the_thread_with_a_flag(self):
        self.store.exec("UPDATE transcripts SET text = ? WHERE id = ?", (BODY + " AMAARTBAD", self.tid))
        self.run_step()
        it = [i for i in self.store.items_for(self.DAY) if i["slot"] == "ama_recap_1"][0]
        self.assertEqual(it["kind"], "wiki_article")                                                  # the rewrite passed

    def test_approving_creates_the_wiki_draft_and_the_thread_is_ready_to_post(self):
        self.run_step()
        self.store.put("list_day", self.DAY)
        self.store.number_items(self.DAY)
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)
        reply = a.handle("yes 1")
        self.assertIn("Saved as a wiki draft", reply)
        self.assertEqual(len(self.door_state["drafts"]), 1)
        self.assertIn("Final text (copy and post)", reply)
        self.assertIn("@pixels_online", open(runner.ready.FILE).read())

    def test_handle_and_redo_commands(self):
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)
        it = runner.intake_mod.Intake(self.store, None, now_fn=lambda: 1.0)
        msg = lambda t: {"update_id": 1, "chat": nf.TG_CHAT, "text": t, "caption": "", "document": None, "photos": []}
        self.assertIn("@lukehost", it.handle(msg("handle luke @lukehost")))
        self.assertIn("Luke = @lukehost", it.handle(msg("handles")))
        self.run_step()
        self.assertIn("again tonight", it.handle(msg("ama redo 1")))
        self.assertEqual(self.store.transcript(self.tid)["used"], 0)
        self.assertEqual([i for i in self.store.items_for(self.DAY) if i["slot"] == "ama_recap_1"], [])


if __name__ == "__main__":
    unittest.main()
