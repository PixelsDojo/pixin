"""One number per item for the whole day (list = show = yes = no = edit), items with a doubt get their own plain line, pixin_status can read a waiting draft, the AMA checks compare with the
whole transcript, and a missing wiki recap draft can be made again."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
import status  # noqa: E402
from night import ama_content, approvals, llm, rules, words, writer  # noqa: E402

DAY = "2026-11-16"


class Numbers(T.Env):
    def setUp(self):
        super().setUp()
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: DAY)
        self.store.put("list_day", DAY)

    def add(self, token, kind="post", platform="X", flags=None):
        return self.store.add_item(DAY, "slot-" + token, kind, platform, "topic " + token, "gm @pixels_online text " + token, writer="p1/m", checker="p2/m", flags=flags or [])

    def lines(self, listing):
        return {int(m.group(1)): m.group(2) for m in re.finditer(r"(?m)^(\d+)\. (.*)$", listing)}

    def test_every_list_number_opens_and_approves_exactly_that_item(self):
        ids = {t: self.add(t) for t in ("AAA", "BBB", "CCC", "DDD")}
        self.store.number_items(DAY)
        approvals.render_list(self.store, DAY)                                                      # the 04:30 list
        self.a.handle("yes 1")                                                                      # AAA approved
        self.a.handle("no 3")                                                                       # CCC rejected
        ids["EEE"] = self.add("EEE", "thread")                                                      # a recap arrives later (like the AMA recap) ...
        ids["FFF"] = self.add("FFF")
        listing = approvals.render_list(self.store, DAY)                                            # ... and the list is sent AGAIN
        shown = self.lines(listing)
        want = {"BBB", "DDD", "EEE", "FFF"}
        self.assertEqual({re.search(r"text (\w+)", v).group(1) for v in shown.values()}, want)    # exactly the pending ones are listed
        for number, line in shown.items():
            token = re.search(r"text (\w+)", line).group(1)
            self.assertIn("text " + token, self.a.handle("show %d" % number), "show %d" % number)
            it = self.store.by_number(DAY, number)
            self.assertEqual(it["id"], ids[token], "number %d is %s" % (number, token))
        for number, line in shown.items():                                                          # approve every number: exactly that item changes, nothing else
            token = re.search(r"text (\w+)", line).group(1)
            before = {t: self.store.item(i)["status"] for t, i in ids.items()}
            self.a.handle("yes %d" % number)
            after = {t: self.store.item(i)["status"] for t, i in ids.items()}
            changed = [t for t in ids if before[t] != after[t]]
            self.assertEqual(changed, [token], "yes %d" % number)
            self.assertEqual(after[token], "approved")

    def test_numbers_never_shift_between_lists(self):
        ids = [self.add(t) for t in ("AAA", "BBB", "CCC")]
        first = {self.store.item(i)["number"] for i in ids}
        self.store.number_items(DAY)
        before = {i: self.store.item(i)["number"] for i in ids}
        self.a.handle("yes 1")
        approvals.render_list(self.store, DAY)
        self.store.number_items(DAY)
        after = {i: self.store.item(i)["number"] for i in ids}
        self.assertEqual(before, after)                                                              # list again: nobody moved up
        self.assertEqual(set(before.values()), {1, 2, 3})
        self.assertIsNotNone(first)
        new = self.add("DDD")
        self.store.number_items(DAY)
        self.assertEqual(self.store.item(new)["number"], 4)                                         # a new item gets the next number, never a used one

    def test_old_duplicated_numbers_are_repaired_and_the_pending_item_wins(self):
        old = self.add("OLD")                                                                        # an older tweet, already decided, still carrying number 1 (the bug)
        new = self.add("NEW")
        self.store.exec("UPDATE items SET number = 1, status = 'approved' WHERE id = ?", (old,))
        self.store.exec("UPDATE items SET number = 1 WHERE id = ?", (new,))
        self.assertEqual(self.store.by_number(DAY, 1)["id"], new)                                   # even before the repair a pending item is preferred
        self.store.number_items(DAY)
        self.assertIsNone(self.store.item(old)["number"])
        self.assertEqual(self.store.item(new)["number"], 1)
        self.assertIn("text NEW", self.a.handle("show 1"))
        self.assertNotIn("text OLD", self.a.handle("show 1"))

    def test_edit_note_basic_and_no_use_the_same_numbers(self):
        a = self.add("AAA")
        b = self.add("BBB")
        self.store.number_items(DAY)
        self.a.handle("yes 1")
        c = self.add("CCC")
        self.store.number_items(DAY)
        self.assertEqual(self.store.item(c)["number"], 3)
        self.a.handle("no 3")
        self.assertEqual((self.store.item(a)["status"], self.store.item(b)["status"], self.store.item(c)["status"]), ("approved", "pending", "rejected"))


class DoubtLines(T.Env):
    def setUp(self):
        super().setUp()
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: DAY)
        self.store.put("list_day", DAY)

    def test_an_item_with_a_doubt_gets_its_own_plain_line_and_how_to_read_it(self):
        self.store.add_item(DAY, "s1", "post", "X", "t1", "gm @pixels_online fine one", writer="p1/m", checker="p2/m")
        self.store.add_item(DAY, "s2", "post", "X", "t2", "gm @pixels_online doubtful one", writer="p1/m", checker="p2/m", flags=["checker: unclear", "mentions an exploit/botting wording (hack): check it"])
        self.store.add_item(DAY, "s3", "wiki_article", "X", "t3", "gm @pixels_online with a note", flags=["approving this also saves the wiki recap DRAFT (not public); the thread's link goes to the AMA list page"])
        listing = approvals.render_list(self.store, DAY)
        lines = listing.split("\n")
        i = next(k for k, l in enumerate(lines) if l.startswith("2. "))
        self.assertEqual(lines[i + 1], "   ⚠ My second reader was not sure about it. (and 1 more) Type show 2 to read it.")
        self.assertFalse(lines[i + 2].startswith("   ⚠"))
        self.assertNotIn("⚠", lines[0] + lines[1])
        self.assertEqual(len([l for l in lines if "⚠" in l]), 1)                                      # a note is information, not a doubt: item 3 has no mark
        for bad in ("checker:", "exploit/botting", "RECAP DRAFT", "not in the facts", "flags"):
            self.assertNotIn(bad, listing)
        shown = self.a.handle("show 2")
        self.assertIn("⚠ My second reader was not sure about it.", shown)
        self.assertIn("⚠ It mentions something that sounds like an exploit or botting. Please check it.", shown)
        self.assertIn("Details: checker: unclear; mentions an exploit/botting wording (hack): check it", shown)       # the technical text stays in show N
        self.assertIn("Note: If you approve it, I also save the wiki recap as a draft.", self.a.handle("show 3"))

    def test_plain_flags(self):
        self.assertEqual(words.plain_flag("the number 26 is not in the facts"), ("doubt", "My second reader was not sure about it."))
        self.assertEqual(words.plain_flag("the wiki recap was NOT made (boom)")[0], "doubt")
        self.assertIn("run wiki", words.plain_flag("the wiki recap was NOT made (boom)")[1])
        self.assertEqual(words.plain_flag("something odd")[0], "doubt")
        self.assertEqual(words.plain_flags(["checker: a", "fact-checker: b"]), (["My second reader was not sure about it."], []))


class DraftSection(T.Env):
    def test_pixin_status_reads_a_waiting_draft_in_full_read_only(self):
        article = {"title": "Pixels AMA recap Nov", "summary": "A recap of the AMA with all the confirmed news.", "blocks": [{"type": "tldr", "text": "Short."}, {"type": "h2", "text": "What was announced"},
                                                                                                               {"type": "p", "text": "Twelve quests."}, {"type": "ul", "items": ["one", "two"]}]}
        long_text = "1/5 " + "recap line. " * 60 + "\n---\n2/5 second tweet ENDMARK"
        self.store.add_item(DAY, "ama_recap_1", "wiki_article", "X", "AMA recap", long_text, writer="p1/m", checker="p2/m", flags=["checker: unclear"], payload={"article": article})
        self.store.add_item(DAY, "s2", "post", "X", "t2", "another")
        self.store.number_items(DAY)
        self.store.put("list_day", DAY)
        db = self.store.path
        before = open(db, "rb").read()
        out = status.section("draft", tracker_path=db, item=1)
        self.assertIn("Number 1 (Wiki article and share posts, pending)", out)
        self.assertIn("ENDMARK", out)                                                                # the FULL text, not a preview
        self.assertIn("Doubt: My second reader was not sure about it.", out)
        self.assertIn("WIKI DRAFT: Pixels AMA recap Nov", out)
        self.assertIn("## What was announced", out)
        self.assertIn("Written by p1/m, checked by p2/m.", out)
        self.assertNotIn("checker: unclear", out)
        self.assertEqual(open(db, "rb").read(), before)                                              # read-only: the file is byte for byte the same
        listing = status.section("draft", tracker_path=db)
        self.assertIn("1. Wiki article and share posts - AMA recap", listing)
        self.assertIn("2. X post - t2", listing)
        self.assertIn("is not on the approval list", status.section("draft", tracker_path=db, item=9))

    def test_the_tool_takes_an_item_number(self):
        import pixin_mcp
        d = [t for t in pixin_mcp.tool_definitions() if t["name"] == "pixin_status"][0]
        self.assertEqual(d["inputSchema"]["properties"]["item"], {"type": "integer"})
        self.assertIn("draft", d["inputSchema"]["properties"]["section"]["enum"])


class Checks(T.Env):
    def long_transcript(self):
        filler = "Heidi: the farming team talked about layouts and the shop. Luke: we looked at how the speed boots feel. "
        part = (filler * 300)[:30000]
        return part + " Luke: the Neon Zone update goes live on 26 November with 12 new quests. " + (filler * 300)[:30000] + " Heidi: that was the AMA, thank you."

    def test_the_number_check_compares_with_the_whole_transcript_and_the_checker_model_sees_the_right_part(self):
        tr = self.long_transcript()
        self.assertGreater(len(tr), 60000)
        notes = "Pixels AMA: x (Wed 18 Nov 2026). Source: the AMA transcript.\n- The Neon Zone update is live with 12 new quests"
        fn = ama_content.checker_facts(notes, tr)
        text = "1/3 AMA recap: Neon Zone ships on 26 Nov with 12 quests"
        full, ai = fn(text)
        self.assertEqual(rules.unsupported_facts(text, notes), ["the number 26 is not in the facts"])           # only the short notes: the old behaviour
        self.assertEqual(rules.unsupported_facts(text, full), [])                                               # the whole transcript says it
        self.assertLessEqual(len(ai), writer.CHECK_FACTS)                                                        # what the checker model reads fits its window
        self.assertIn("TRANSCRIPT EXCERPTS", ai)
        self.assertIn("goes live on 26 November", ai)                                                            # the place where 26 is said
        self.assertTrue(ai.startswith(notes))
        self.assertEqual(rules.unsupported_facts("recap: ships on 31 Nov", full), ["the number 31 is not in the facts"])     # a number nobody said is still caught

    def test_a_two_digit_year_is_the_year_in_the_facts(self):
        f = "Pixels AMA: x (Wed 18 Nov 2026)."
        self.assertEqual(rules.unsupported_facts("gm, the '26 roadmap", f), [])
        self.assertEqual(rules.unsupported_facts("ships on 26 Nov", f), ["the number 26 is not in the facts"])
        self.assertEqual(rules.unsupported_facts("ships on 26 Nov, '26 plans", f), ["the number 26 is not in the facts"])

    def test_the_writer_passes_the_thread_with_the_whole_transcript_and_drops_it_without(self):
        tr = self.long_transcript()
        notes = "Pixels AMA: x (Wed 18 Nov 2026). Source: the AMA transcript.\n- The Neon Zone update is live with 12 new quests"
        real = llm.complete
        seen = {}

        def fake(system, user, **kw):
            if "TASK: CHECK" in user:
                seen["check"] = user
                return {"text": '{"ok": true, "basic": false, "problems": []}', "provider": "p2", "model": "m"}
            return {"text": "AMA recap: the Neon Zone update ships on 26 Nov with 12 new quests @pixels_online", "provider": "p1", "model": "m"}
        llm.complete = fake
        try:
            with self.assertRaises(writer.Dropped):
                writer.make("ama_thread", "write", notes, needs_tag=True, audience="any")
            out = writer.make("ama_thread", "write", notes, needs_tag=True, audience="any", check_facts=ama_content.checker_facts(notes, tr))
        finally:
            llm.complete = real
        self.assertIn("26 Nov", out["text"])
        self.assertIn("goes live on 26 November", seen["check"])                                                # the checker model was given the excerpt

    def test_the_number_check_logs_where_the_number_stands(self):
        logged = []
        real = llm.complete
        llm.complete = lambda system, user, **kw: {"text": "AMA recap: 26 things @pixels_online", "provider": "p1", "model": "m"}
        try:
            with self.assertRaises(writer.Dropped):
                writer.make("ama_thread", "write", "Pixels AMA: 12 quests", needs_tag=True, audience="any", log=logged.append)
        finally:
            llm.complete = real
        self.assertTrue(any("the number 26 is not in the facts (it stands in:" in l and "26 things" in l for l in logged), logged)


class WikiAgain(T.Env):
    def setUp(self):
        super().setUp()
        os.environ["PIXIN_NIGHT_NOW"] = T.at(DAY, 12, 0).isoformat()
        self.eng = self.engine()
        self.eng.prepare(DAY)
        self.n = self.store.add_ama("v1", "Pixels AMA with the team - November", "", "2026-11-16 15:00:00", "youtube", date_source="owner")
        self.tid = self.store.add_transcript(self.n, "Luke: update goes live on 26 November. " * 30, 1, "test")
        facts = "Pixels AMA: x (Mon 16 Nov 2026).\n- The Neon Zone update is live with 12 new quests"
        self.item = self.store.add_item(DAY, "ama_recap_%d" % self.n, "thread", "X", "AMA recap", "1/2 recap\n---\n2/2 more", flags=["the wiki recap was NOT made (boom)"], payload={"facts": facts})
        self.store.number_items(DAY)

    def test_the_missing_wiki_draft_is_made_again_and_the_item_keeps_its_number(self):
        article = {"title": "Pixels AMA recap Nov", "summary": "s" * 60, "category": "News", "difficulty": "Beginner", "keywords": ["x"], "blocks": [{"type": "tldr", "text": "t"}]}
        calls = []
        real = ama_content.make_article
        ama_content.make_article = lambda *a, **k: (calls.append(k.get("check_facts")), {"article": article, "writer": "p1/m", "checker": "p2/m", "flags": []})[1]
        try:
            made, failed, lines = self.eng.ama_wiki_now()
        finally:
            ama_content.make_article = real
        self.assertEqual((made, failed), (1, 0))
        it = self.store.item(self.item)
        self.assertEqual((it["kind"], it["number"], it["status"]), ("wiki_article", 1, "pending"))
        self.assertEqual(it["payload"]["article"]["title"], "Pixels AMA recap Nov")
        self.assertTrue(any("approving this also saves the wiki recap DRAFT" in f for f in it["flags"]))
        self.assertFalse(any("NOT made" in f for f in it["flags"]))
        full, _ai = calls[0]("x 26")
        self.assertIn("goes live on 26 November", full)                                                      # it checks against the whole transcript
        self.assertEqual(self.eng.ama_wiki_now()[2], ["no AMA recap on the list is missing its wiki draft"])   # nothing left to do

    def test_a_failure_changes_nothing_and_says_why(self):
        real = ama_content.make_article

        def boom(*a, **k):
            raise writer.Dropped("the number 99 is not in the facts")
        ama_content.make_article = boom
        try:
            made, failed, lines = self.eng.ama_wiki_now()
        finally:
            ama_content.make_article = real
        self.assertEqual((made, failed), (0, 1))
        self.assertEqual(self.store.item(self.item)["kind"], "thread")
        self.assertIn("could not be made again", lines[0])

    def test_run_wiki_is_a_job_in_telegram(self):
        from night import runjobs
        import run_once
        self.assertEqual(runjobs.lookup("wiki")[1], "ama_wiki")
        self.assertIn("ama_wiki", run_once.JOBS)
        self.assertIn("ama_wiki", status.JOB_HELP)


if __name__ == "__main__":
    unittest.main()
