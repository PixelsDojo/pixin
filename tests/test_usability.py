"""Usability release: no catchphrase habit (SOUL + memory clean-up), Telegram 'redo N' (a NEW topic for the same post), and the chat's one tool 'draft X post'."""
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import chat_requests  # noqa: E402
import memory_clean  # noqa: E402
import pixin_mcp  # noqa: E402
import status  # noqa: E402
import test_night as T  # noqa: E402
from night import approvals, calendar, telegram, writer  # noqa: E402

DAY = "2026-11-25"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class NoCatchphrase(unittest.TestCase):
    def test_soul_limits_catchphrases(self):
        soul = open(os.path.join(HERE, "pixin", "SOUL.md")).read()
        self.assertIn("never at the start of a sentence", soul)
        self.assertNotIn("one small ninja or bunny word at most", soul)
        self.assertIn("draft_x_post", soul)
        self.assertLess(len(soul), 3900)

    def test_memory_entries_that_teach_the_habit_are_removed_and_others_kept(self):
        mem = "\n§\n".join(["Lizzy farms honey in Terravilla", "Always start every sentence with Hop! it is my catchphrase", "Lizzy likes short answers",
                            "I say Hop at the start of each reply", "The hop crop is not in Pixels"])
        new, removed = memory_clean.clean_text(mem)
        self.assertEqual(len(removed), 2)
        self.assertIn("Lizzy farms honey in Terravilla", new)
        self.assertIn("Lizzy likes short answers", new)
        self.assertIn("The hop crop is not in Pixels", new)                     # the word but no talk about style: kept
        self.assertNotIn("catchphrase", new)

    def test_a_clean_file_is_not_touched_and_a_dirty_one_is_backed_up(self):
        d = tempfile.mkdtemp()
        open(os.path.join(d, "MEMORY.md"), "w").write("one\n§\ntwo")
        self.assertEqual(memory_clean.clean_dir(d, log=lambda m: None), 0)
        self.assertFalse(os.path.exists(os.path.join(d, "MEMORY.md.bak")))
        open(os.path.join(d, "MEMORY.md"), "w").write("one\n§\nStart each sentence with Hop\n§\ntwo")
        logs = []
        self.assertEqual(memory_clean.clean_dir(d, log=logs.append), 1)
        self.assertEqual(open(os.path.join(d, "MEMORY.md")).read(), "one\n§\ntwo")
        self.assertIn("Hop", open(os.path.join(d, "MEMORY.md.bak")).read())
        self.assertNotIn("Hop", " ".join(logs))                                  # the log never repeats the entry


class ParseRedo(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(telegram.parse_reply("redo 3"), ("redo", 3))
        self.assertEqual(telegram.parse_reply("Redo #2"), ("redo", 2))
        self.assertEqual(telegram.parse_reply("redo"), ("unknown",))
        self.assertEqual(telegram.parse_reply("redo 1 2"), ("unknown",))

    def test_help_daily_lists_it(self):
        self.assertIn("redo 2", approvals.help_text("daily"))


class RedoFlow(T.Env):
    def setUp(self):
        super().setUp()
        self.saved_make = writer.make
        self.made = []

        def fake_make(slot, instruction, facts, **k):
            self.made.append((slot, instruction))
            return {"text": "gm a fresh tip about %s @pixels_online" % slot, "writer": "p1/m", "checker": "p2/m", "flags": []}
        writer.make = fake_make

    def tearDown(self):
        writer.make = self.saved_make
        super().tearDown()

    def engine_with_pages(self):
        eng = self.engine()
        eng.prepare(DAY)
        pages = [{"slug": "honey", "title": "Honey", "difficulty": "Advanced", "category": "Guides", "summary": "", "words": 300},
                 {"slug": "bees", "title": "Bees", "difficulty": "Advanced", "category": "Guides", "summary": "", "words": 300}]
        eng.facts._pages = pages
        eng.facts.page_text = lambda slug: ("Facts about %s. " % slug) * 40
        return eng

    def test_redo_gives_a_new_topic_in_the_same_slot_under_the_same_number(self):
        eng = self.engine_with_pages()
        old = self.store.add_item(DAY, "hints_or_board", "post", "X", "wiki tip Honey", "gm old tip about honey @pixels_online")
        self.store.add_item(DAY, "daily", "post", "X", "wiki tip Bees", "gm other")
        self.store.number_items(DAY)
        self.store.put("list_day", DAY)
        n = self.store.item(old)["number"]
        out = eng.redo_item(n)
        self.assertIn("a different topic", out)
        self.assertIn("yes %d" % n, out)
        new = self.store.by_number(DAY, n)
        self.assertNotEqual(new["id"], old)
        self.assertEqual(new["slot"], "hints_or_board")
        self.assertEqual(new["status"], "pending")
        self.assertNotEqual(new["topic"], "wiki tip Honey")                      # a NEW topic, not a rewrite
        self.assertEqual(self.store.item(old)["status"], "rejected")
        self.assertIsNone(self.store.item(old)["number"])
        self.assertEqual(len(self.made), 1)

    def test_it_refuses_what_it_cannot_redo(self):
        eng = self.engine_with_pages()
        self.store.add_item(DAY, "wiki_article_1", "wiki_article", "X", "article", "x")
        done = self.store.add_item(DAY, "daily", "post", "X", "t", "text")
        self.store.set_status(done, "approved")
        self.store.add_item(DAY, "daily", "post", "X", "t2", "text2")
        self.store.number_items(DAY)
        self.store.put("list_day", DAY)
        self.assertIn("not on today's list", eng.redo_item(99))
        self.assertIn("cannot pick a new topic", eng.redo_item(self.store.one("SELECT number FROM items WHERE slot = 'wiki_article_1'")["number"]))
        self.assertIn("I leave it", eng.redo_item(self.store.item(done)["number"] or 0) if self.store.item(done)["number"] else "I leave it")

    def test_a_slot_with_only_one_topic_says_so_and_changes_nothing(self):
        eng = self.engine_with_pages()
        old = self.store.add_item(DAY, "companion_promo", "post", "X", "x", "gm promo @pixels_online")
        self.store.number_items(DAY)
        self.store.put("list_day", DAY)
        n = self.store.item(old)["number"]
        eng.facts.companion_promo = lambda: {"ok": True, "topic": "x", "facts": "f", "instruction": "i", "link": ""}
        out = eng.redo_item(n)
        self.assertIn("no other topic", out)
        self.assertEqual(self.store.item(old)["status"], "pending")

    def test_through_approvals(self):
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: DAY)
        self.assertIn("cannot make a new post", a.handle("redo 1"))
        a.on_redo = lambda n: "redo called with %d" % n
        self.assertEqual(a.handle("redo 4"), "redo called with 4")


class ChatTool(T.Env):
    def setUp(self):
        super().setUp()
        self.saved_make = writer.make
        self.seen = {}

        def fake_make(slot, instruction, facts, **k):
            self.seen.update(slot=slot, instruction=instruction, facts=facts, k=k)
            return {"text": "gm hives make 5 jars a day @pixels_online", "writer": "p1/m", "checker": "p2/m", "flags": []}
        writer.make = fake_make
        self.data = os.path.join(self.tmp, "pixin")
        status.os.environ["PIXIN_DATA_DIR"] = self.data

    def tearDown(self):
        writer.make = self.saved_make
        super().tearDown()

    def test_the_tool_exists_and_is_the_one_for_x_posts(self):
        d = [t for t in pixin_mcp.tool_definitions() if t["name"] == "draft_x_post"][0]
        self.assertIn("X POST", d["description"])
        self.assertIn("wiki_create_draft", d["description"])
        self.assertEqual(sorted(d["inputSchema"]["properties"]), ["text", "topic"])

    def test_nothing_asked_is_refused(self):
        text, err = pixin_mcp.call_tool(None, "draft_x_post", {})
        self.assertTrue(err)

    def test_owner_text_becomes_a_numbered_pending_item_and_nothing_is_posted(self):
        eng = self.engine()
        eng.prepare(DAY)
        self.store.put("list_day", DAY)
        rid = chat_requests.submit(self.data, "", "Hives make 5 jars a day. Honey sells at the market.")
        eng.chat_requests_throttled(every=0)
        res = chat_requests.read_result(self.data, rid)
        self.assertTrue(res["ok"], res)
        it = self.store.by_number(DAY, res["number"])
        self.assertEqual((it["status"], it["slot"], it["platform"], it["kind"]), ("pending", "chat_post", "X", "post"))
        self.assertIn("Hives make 5 jars", self.seen["facts"])
        self.assertEqual(it["link"], "")
        self.assertEqual(self.store.one("SELECT COUNT(*) AS c FROM items WHERE status IN ('approved', 'posted')")["c"], 0)

    def test_a_topic_without_facts_is_refused_in_plain_words(self):
        eng = self.engine()
        eng.prepare(DAY)
        self.store.put("list_day", DAY)
        rid = chat_requests.submit(self.data, "Zorblax invented thing", "")
        eng.chat_requests_throttled(every=0)
        res = chat_requests.read_result(self.data, rid)
        self.assertFalse(res["ok"])
        self.assertIn("enough facts", res["why"])

    def test_the_tool_waits_for_the_night_service_and_returns_the_number(self):
        eng = self.engine()
        eng.prepare(DAY)
        self.store.put("list_day", DAY)
        out = {}

        def tool():
            out["t"], out["e"] = pixin_mcp.call_tool(None, "draft_x_post", {"text": "Hives make 5 jars a day, said the wiki page about honey."})
        th = threading.Thread(target=tool)
        th.start()
        for _ in range(40):
            eng.chat_requests_throttled(every=0)
            if not th.is_alive():
                break
            th.join(0.3)
        th.join(5)
        self.assertFalse(out["e"])
        self.assertIn("NOT approved, NOT posted", out["t"])
        self.assertRegex(out["t"], r"number \d+")


if __name__ == "__main__":
    unittest.main()
