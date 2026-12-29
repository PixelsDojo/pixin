"""Two fixes in one release: (1) the checker ignores thread numbering; (2) every message to the owner is plain language (docs/p3-spec.md, "How Pixin talks to Lizzy")."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import approvals, llm, rules, telegram, words, writer  # noqa: E402

FACTS = "AMA 1 with Luke and Heidi aired on 18 Nov 2026. The team confirmed 12 new quests and a Halloween event on 25 Nov."
# words and phrases the owner must never see in a normal message (they are allowed in "show N", "show dropped", the logs and the deploy log)
BANNED = ("not in the facts", "facts", "checker", "item dropped", "reason:", "thread:", "tracker", "slot", "payload", "PIXIN_RUN_ONCE", "Traceback", "Error:", "wiki door", "snapshot", "ledger")


class Numbering(T.unittest.TestCase):
    def test_every_kind_of_thread_numbering_is_ignored(self):
        numbered = [
            "1/5 gm AMA 1 recap\n---\n2/5 The team confirmed 12 new quests\n---\n4/5 Halloween event on 25 Nov\n---\n5/5 Read more",
            "1/ gm AMA 1 recap\n---\n2/ 12 new quests\n---\n4/ Halloween on 25 Nov\n---\n5/ Read more",
            "1. gm AMA 1 recap\n---\n2. 12 new quests\n---\n4. Halloween on 25 Nov\n---\n5. Read more",
            "1) gm AMA 1 recap\n---\n2) 12 new quests\n---\n4) Halloween on 25 Nov\n---\n5) Read more",
            "(1/5) gm AMA 1 recap\n---\n(2/5) 12 new quests\n---\n[4/5] Halloween on 25 Nov\n---\n[5/5] Read more",
            "Part 1\ngm AMA 1 recap\n---\nPart 2\n12 new quests\n---\nTweet 4: Halloween on 25 Nov\n---\nTweet 5: Read more",
            "1 of 5 gm AMA 1 recap\n---\n2 of 5 12 new quests\n---\n4 of 5 Halloween on 25 Nov",
            "1️⃣ gm AMA 1 recap\n---\n2️⃣ 12 new quests\n---\n4️⃣ Halloween on 25 Nov\n---\n5️⃣ Read more",
            "\U0001F9F5 1/5 gm AMA 1 recap\n---\n2/5 12 new quests\n---\n4/5 Halloween on 25 Nov",
        ]
        for text in numbered:
            self.assertEqual(rules.unsupported_facts(text, FACTS), [], text[:40])

    def test_real_numbers_are_still_checked(self):
        self.assertEqual(rules.unsupported_facts("1/5 gm 12 new quests", FACTS), [])
        self.assertIn("the number 13 is not in the facts", rules.unsupported_facts("1/5 gm 13 new quests", FACTS))
        self.assertIn("the number 7 is not in the facts", rules.unsupported_facts("2. The team confirmed 7 new quests", FACTS))
        self.assertIn("the number 30 is not in the facts", rules.unsupported_facts("Part 1\nHalloween on 30 Nov", FACTS))
        self.assertIn("the number 3 is not in the facts", rules.unsupported_facts("1/ gm\n---\n3 new quests", FACTS))             # a number at the start of a line with no marker is a fact

    def test_the_fact_checker_is_told_to_ignore_numbering(self):
        seen = {}
        real = llm.complete

        def fake(system, user, **kw):
            seen["user"] = user
            return {"text": '{"ok": true, "basic": false, "problems": []}', "provider": "p2", "model": "m"}
        llm.complete = fake
        try:
            writer.ai_check("1/5 gm AMA 1", FACTS, "p1")
        finally:
            llm.complete = real
        self.assertIn("IGNORE thread numbering", seen["user"])


class DailyList(T.Env):
    DAY = "2026-11-16"

    def setUp(self):
        super().setUp()
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)
        self.store.add_item(self.DAY, "daily", "post", "X", "tip farming", "gm @pixels_online water crops https://www.pixelsdojo.xyz/pages/farming-basics", writer="p1/m", checker="p2/m", flags=["checker: unclear"])
        self.store.add_item(self.DAY, "ama_recap_1", "thread", "X", "AMA recap", "1/5 gm AMA 1 recap\n---\n2/5 12 new quests", writer="p1/m", checker="p2/m")
        self.store.add_item(self.DAY, "wiki_article_1", "question", "—", "honey", "For the \"Honey\" article I do not have enough information. Send me what you know. Type: note N: <what you know>")
        item = self.store.add_item(self.DAY, "fb", "dropped", "—", "AMA recap AMA 1", "x", payload={"reason": "the number 1 is not in the facts"})
        self.store.exec("UPDATE items SET text = ?, status = 'dropped' WHERE id = ?", (words.dropped_line("AMA recap AMA 1", "the number 1 is not in the facts"), item))
        self.store.put("list_day", self.DAY)
        self.listing = approvals.render_list(self.store, self.DAY)

    def test_the_daily_list_has_no_command_menu_and_no_technical_words(self):
        for menu in ("yes all", "ama list", "giveaway prize", "event time", "winner @", "basic:", "posted all", "handle luke", "transcript:", "share N"):
            self.assertNotIn(menu, self.listing)
        for bad in BANNED:
            self.assertNotIn(bad, self.listing, bad)
        self.assertNotIn("not in the facts", self.listing)

    def test_greeting_then_at_most_six_lines_then_numbered_one_line_items_then_one_closing_line(self):
        lines = self.listing.split("\n")
        self.assertTrue(lines[0].startswith("Hi Lizzy, it is Monday 16 Nov"), lines[0])
        first_item = next(i for i, l in enumerate(lines) if re.match(r"^1\. ", l))
        self.assertLessEqual(first_item, 6)
        items = [l for l in lines if re.match(r"^\d+\. ", l)]
        self.assertEqual(len(items), 3)
        self.assertTrue(all(len(l) < 130 for l in items))                                         # one plain line each
        self.assertEqual(lines[-1], "Type help for all commands.")
        self.assertIn("I skipped 1 idea", self.listing)                                           # the skipped idea is one plain sentence, never the raw reason

    def test_show_n_and_show_dropped_keep_the_technical_details(self):
        self.assertIn("written by p1/m, checked by p2/m", self.a.handle("show 1"))
        self.assertIn("checker: unclear", self.a.handle("show 1"))
        self.assertIn("the number 1 is not in the facts", self.a.handle("show dropped"))

    def test_an_empty_day_is_friendly_and_short(self):
        self.store.exec("DELETE FROM items")
        text = approvals.render_list(self.store, self.DAY)
        self.assertIn("Nothing needs your yes today", text)
        self.assertLessEqual(len(text.split("\n")), 6)
        self.assertTrue(text.rstrip().endswith("Type help for all commands."))


class Help(T.Env):
    DAY = "2026-11-16"

    def setUp(self):
        super().setUp()
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)

    def test_help_is_split_in_five_groups_and_each_group_stands_alone(self):
        full = self.a.handle("help")
        for title in ("Daily list", "AMAs", "Events", "Giveaways", "Articles"):
            self.assertIn(title, full)
        for key, want, other in (("daily", "yes 1 3", "winner @name"), ("amas", "ama list", "yes 1 3"), ("events", "event time 3 17:00", "ama list"),
                                 ("giveaways", "giveaway prize:", "event time"), ("articles", "share 5", "giveaway prize")):
            part = self.a.handle("help " + key)
            self.assertIn(want, part, key)
            self.assertNotIn(other, part, key)
        self.assertIn("do not know that group", self.a.handle("help zzz"))
        self.assertEqual(telegram.parse_reply("help daily"), ("help", "daily"))
        self.assertEqual(telegram.parse_reply("help"), ("help",))

    def test_a_message_that_is_not_understood_does_not_dump_the_menu(self):
        real = llm.complete
        llm.complete = lambda *a, **k: (_ for _ in ()).throw(llm.LLMUnavailable("no model could answer"))
        try:
            r = self.a.handle("blah blah")
        finally:
            llm.complete = real
        self.assertNotIn("yes 1 3", r)
        self.assertNotIn("Daily list", r)
        self.assertIn("type a command", r.lower())
        self.assertIn("help", r.lower())

    def test_every_command_in_the_help_still_parses(self):
        for cmd in ("yes 1 3", "no 2", "show 2", "list", "edit 2: shorter", "note 4: x", "basic 2", "basic: clayum", "posted 14", "posted all", "voice: a post", "status",
                    "show dropped", "giveaway 2026-12-12", "giveaway prize: x", "giveaway runnerups: x", "giveaway", "giveaway post", "winner @a", "runnerup @a",
                    "winner remove @a", "giveaway winners", "giveaway ends 2026-12-19"):
            self.assertNotEqual(telegram.parse_reply(cmd), ("unknown",), cmd)


class Sweep(T.Env):
    """The replies to the commands she types most: none of them may show an internal word or a raw error."""
    DAY = "2026-11-16"

    def test_replies_are_plain(self):
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)
        self.store.add_item(self.DAY, "daily", "post", "X", "tip", "gm @pixels_online water crops", writer="p1/m", checker="p2/m")
        self.store.add_item(self.DAY, "q", "question", "—", "honey", "What is happening this week? Type: note N: <what is on>")
        self.store.put("list_day", self.DAY)
        self.store.number_items(self.DAY)
        for cmd in ("yes 2", "yes 9", "no 9", "edit 9: shorter", "note 9: x", "posted 99", "giveaway", "giveaway prize: a NFT", "winner @a", "status", "blah", "help zzz"):
            reply = a.handle(cmd)
            for bad in ("not in the facts", "checker", "item dropped", "Traceback", "reason:", "ledger", "tracker", "snapshot", "wiki door", "PROBLEM -", "What to do:"):
                self.assertNotIn(bad, reply, "%s -> %s" % (cmd, reply[:120]))


class Words(T.unittest.TestCase):
    def test_greeting_has_weekday_and_date(self):
        self.assertEqual(words.greeting("2026-11-23"), "Hi Lizzy, it is Monday 23 Nov.")

    def test_a_dropped_line_is_plain_and_says_nothing_is_needed(self):
        for raw in ("the number 13 is not in the facts", "fact-checker: the date is wrong", "the thread must have 4 to 6 tweets (it has 3)", "no other provider could fact-check it", "too basic: Clayum"):
            line = words.dropped_line("AMA recap", raw)
            self.assertIn("You do not need to do anything", line)
            for bad in BANNED:
                self.assertNotIn(bad, line, raw)
        self.assertIn("try again tomorrow night", words.dropped_line("AMA recap", "boom", retry=True))


if __name__ == "__main__":
    T.unittest.main()
