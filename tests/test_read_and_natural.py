"""Read must show a wiki article in full, and plain messages must map to the existing commands."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import approvals, llm, runner, telegram  # noqa: E402

DAY = "2026-12-29"

# Today's live event_wiki item: the stored text is only the title and summary. The article body lives in payload.article.
WINTER_ARTICLE = {
    "title": "Winter Series 2026",
    "summary": "Join the Winter Series 2026 in Pixels. Celebrate the holidays and enjoy special activities.",
    "category": "Events",
    "difficulty": "Intermediate",
    "keywords": ["winter", "series"],
    "blocks": [
        {"type": "tldr", "text": "The Winter Series 2026 is a holiday event in Pixels."},
        {"type": "h2", "text": "What the Winter Series is"},
        {"type": "p", "text": "Players can join festive activities across the world during the Winter Series 2026."},
        {"type": "h2", "text": "Credits & Creator Codes"},
        {"type": "ul", "items": ["@farmqueen — creator code FARMQUEEN"]},
    ],
}
WINTER_TEXT = WINTER_ARTICLE["title"] + "\n" + WINTER_ARTICLE["summary"]
WINTER_FLAGS = [
    "15 single-source claim(s) flagged as uncertain",
    "no claim was repeated by two creators",
]


class ReadWikiArticle(T.Env):
    def setUp(self):
        super().setUp()
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: DAY)
        self.store.put("list_day", DAY)
        self.wiki_id = self.store.add_item(
            DAY, "event_wiki", "wiki_article", "wiki", "wiki: Winter Series 2026", WINTER_TEXT,
            writer="cloudflare/@cf/mistralai/mistral-small-3.1-24b-instruct",
            flags=WINTER_FLAGS,
            payload={"article": WINTER_ARTICLE, "multi_creator": True, "facts": "Winter Series 2026"},
        )
        self.store.add_item(DAY, "hints_or_board", "post", "X", "Dojo Tip of the Day",
                            "The Festive Shop is hidden in the winter village. @pixels_online")
        approvals.render_list(self.store, DAY)
        self.n = self.store.item(self.wiki_id)["number"]

    def test_show_1_on_a_live_event_wiki_item_shows_the_full_article(self):
        shown = self.a.handle("show %d" % self.n)
        self.assertIn("Winter Series 2026", shown)
        self.assertIn("Players can join festive activities across the world during the Winter Series 2026.", shown)
        self.assertIn("What the Winter Series is", shown)
        self.assertIn("creator code FARMQUEEN", shown)
        self.assertNotEqual(shown.strip(), "")
        # The old bug: Read only returned the title and summary stored in item text.
        self.assertGreater(len(shown), len(WINTER_TEXT) + 40)

    def test_read_alias_and_the_read_button_show_the_same_article(self):
        typed = self.a.handle("read %d" % self.n)
        self.assertIn("Players can join festive activities", typed)
        eng = runner.Engine(self.store, self.door, None, None, None)
        tapped = eng.button("s:%d" % self.n)
        self.assertIn("Players can join festive activities", tapped)
        self.assertIn("What the Winter Series is", tapped)

    def test_a_long_article_is_returned_in_full_so_telegram_can_split_it(self):
        long_blocks = [{"type": "p", "text": "Paragraph %d. %s" % (i, "Winter festival details. " * 20)} for i in range(40)]
        article = dict(WINTER_ARTICLE, blocks=long_blocks)
        self.store.exec("UPDATE items SET payload = ? WHERE id = ?",
                        (json.dumps({"article": article, "multi_creator": True}), self.wiki_id))
        shown = self.a.handle("show %d" % self.n)
        self.assertIn("Paragraph 0.", shown)
        self.assertIn("Paragraph 39.", shown)
        self.assertGreater(len(shown), telegram.LIMIT)
        bot = telegram.Bot(token="t", chat_id="1", opener=lambda *a, **k: None)
        parts, cur = [], ""
        for line in shown.split("\n"):
            if len(cur) + len(line) + 1 > telegram.LIMIT and cur:
                parts.append(cur)
                cur = ""
            cur += line + "\n"
        if cur.strip():
            parts.append(cur)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= telegram.LIMIT + 1 for p in parts))
        self.assertEqual("".join(parts).replace("\n", ""), shown.replace("\n", ""))

    def test_read_works_for_every_item_kind_on_the_list(self):
        kinds = [
            ("post", "X", "A farming tip", "Water your crops every morning. @pixels_online", None),
            ("news", "X", "Pixels Post news", "The Neon Zone is open. @pixels_online", None),
            ("thread", "X", "AMA recap thread", "1/2 gm AMA recap\n---\n2/2 twelve new quests", None),
            ("wiki_article", "X", "Honey wiki article", "gm @pixels_online new article on honey",
             {"article": {"title": "Honey in Pixels", "summary": "How honey works in Pixels and where to find it.",
                          "blocks": [{"type": "h2", "text": "Where"}, {"type": "p", "text": "Find bees near the flower fields."}]}}),
            ("alert", "—", "Heads-up", "The Farming Festival starts on Friday.", None),
            ("voice_guide", "—", "Writing style", "Short sentences. Warm tone. No hype.", None),
            ("giveaway", "X", "Giveaway reminder", "The giveaway ends on 19 Dec.", None),
            ("mention_reply", "X", "Reply to a mention", "Thanks for the question about honey.", None),
            ("question", "—", "wiki tip", "Which advanced topic should I cover next?", None),
        ]
        day = "2026-12-28"
        store_ids = []
        for i, (kind, platform, topic, text, payload) in enumerate(kinds, 1):
            store_ids.append(self.store.add_item(day, "kind-%d" % i, kind, platform, topic, text, payload=payload, writer="p1/m"))
        self.store.put("list_day", day)
        approvals.render_list(self.store, day)
        a = approvals.Approvals(self.store, self.door, day_fn=lambda: day)
        for iid, (kind, _p, _t, text, payload) in zip(store_ids, kinds):
            n = self.store.item(iid)["number"]
            shown = a.handle("show %d" % n)
            self.assertIn("%d." % n, shown, kind)
            if kind == "wiki_article":
                self.assertIn("Find bees near the flower fields.", shown, kind)
                self.assertIn("gm @pixels_online new article on honey", shown, kind)
            else:
                self.assertIn(text.split("\n")[0][:20], shown, kind)


class NaturalReplies(T.Env):
    def setUp(self):
        super().setUp()
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: DAY)
        self.store.put("list_day", DAY)
        self.wiki = self.store.add_item(
            DAY, "event_wiki", "wiki_article", "wiki", "wiki: Winter Series 2026", WINTER_TEXT,
            payload={"article": WINTER_ARTICLE, "multi_creator": True})
        self.tip = self.store.add_item(DAY, "hints_or_board", "post", "X", "Dojo Tip of the Day: Festive Shop",
                                       "The Festive Shop is hidden in the winter village. @pixels_online")
        approvals.render_list(self.store, DAY)
        self.n_wiki = self.store.item(self.wiki)["number"]
        self.n_tip = self.store.item(self.tip)["number"]
        self.calls = []
        self.real = llm.complete

    def tearDown(self):
        llm.complete = self.real
        super().tearDown()

    def mock(self, payload):
        def fake(system, user, **kw):
            self.calls.append({"system": system, "user": user, "kw": kw})
            text = payload if isinstance(payload, str) else json.dumps(payload)
            return {"text": text, "provider": "p1", "model": "m"}
        llm.complete = fake

    def test_help_says_she_can_just_type_normally(self):
        self.assertIn("just type normally", self.a.handle("help").lower())

    def test_exact_commands_and_buttons_do_not_call_the_llm(self):
        self.mock({"confidence": "high", "actions": [{"do": "list"}]})
        shown = self.a.handle("show %d" % self.n_wiki)
        self.assertIn("Players can join festive activities", shown)
        self.assertEqual(self.calls, [])
        self.assertEqual(telegram.parse_reply("yes %d" % self.n_tip), ("yes", [self.n_tip]))

    def test_garbled_show_me_the_wiki_one_reads_the_article(self):
        self.mock({"confidence": "high", "question": "",
                   "actions": [{"do": "show", "numbers": [self.n_wiki]}]})
        reply = self.a.handle("shw me the wikki one pls")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["kw"].get("role"), "chat")
        self.assertIn("shw me the wikki one pls", self.calls[0]["user"])
        self.assertIn("Winter Series 2026", self.calls[0]["user"])
        self.assertIn("Players can join festive activities", reply)
        self.assertEqual(self.store.item(self.wiki)["status"], "pending")

    def test_read_the_festive_tip_and_whats_waiting_run_straight_away(self):
        self.mock({"confidence": "high", "actions": [{"do": "show", "numbers": [self.n_tip]}]})
        tip = self.a.handle("read the festive tip")
        self.assertIn("Festive Shop", tip)
        self.mock({"confidence": "high", "actions": [{"do": "list"}]})
        listing = self.a.handle("what's waiting")
        self.assertIn("Winter Series 2026", listing)
        self.assertIsNone(self.store.get("nl_pending") or None)

    def test_low_confidence_asks_one_short_question(self):
        self.mock({"confidence": "low", "question": "Do you mean the wiki article or the festive tip?", "actions": []})
        reply = self.a.handle("that one")
        self.assertEqual(reply, "Do you mean the wiki article or the festive tip?")
        self.assertEqual(self.store.item(self.wiki)["status"], "pending")
        self.assertEqual(self.store.item(self.tip)["status"], "pending")

    def test_approve_both_asks_for_confirmation_before_acting(self):
        self.mock({"confidence": "high",
                   "actions": [{"do": "yes", "numbers": [self.n_wiki, self.n_tip]}]})
        reply = self.a.handle("approve both")
        self.assertIn("I understood:", reply)
        self.assertIn("Tap Yes", reply)
        self.assertEqual(self.store.item(self.wiki)["status"], "pending")
        self.assertEqual(self.store.item(self.tip)["status"], "pending")
        self.assertEqual(self.a.reply_markup["inline_keyboard"][0][0]["callback_data"], "cy:1")
        self.assertEqual(self.a.reply_markup["inline_keyboard"][0][1]["callback_data"], "cn:1")
        done = self.a.confirm_nl(True)
        self.assertEqual(self.store.item(self.tip)["status"], "approved")
        self.assertEqual(self.store.item(self.wiki)["status"], "approved")
        self.assertTrue(done)

    def test_yes_to_the_tip_but_not_the_wiki_waits_for_yes(self):
        self.mock({"confidence": "high", "actions": [
            {"do": "yes", "numbers": [self.n_tip]},
            {"do": "no", "numbers": [self.n_wiki]},
        ]})
        reply = self.a.handle("yes to the tip but not the wiki")
        self.assertIn("I understood:", reply)
        self.assertEqual(self.store.item(self.tip)["status"], "pending")
        self.a.handle("yes")
        self.assertEqual(self.store.item(self.tip)["status"], "approved")
        self.assertEqual(self.store.item(self.wiki)["status"], "rejected")

    def test_run_the_ama_recap_asks_before_starting_the_job(self):
        started = []
        self.a.on_run = lambda job: started.append(job) or "Started: ama"
        self.mock({"confidence": "high", "actions": [{"do": "run", "job": "ama"}]})
        reply = self.a.handle("run the ama recap")
        self.assertIn("I understood:", reply)
        self.assertEqual(started, [])
        self.a.handle("no")
        self.assertEqual(started, [])
        self.mock({"confidence": "high", "actions": [{"do": "run", "job": "ama"}]})
        self.a.handle("run the ama recap")
        self.a.confirm_nl(True)
        self.assertEqual(started, ["ama"])

    def test_edit_from_plain_words_rewrites_without_approving(self):
        self.mock({"confidence": "high", "actions": [
            {"do": "edit", "numbers": [self.n_tip], "instruction": "shorter and less formal"}]})
        # writer.edit uses the fake providers in Env
        reply = self.a.handle("make number 2 shorter and less formal")
        self.assertIn("rewritten", reply.lower())
        self.assertEqual(self.store.item(self.tip)["status"], "pending")

    def test_llm_unavailable_falls_back_to_a_friendly_command_hint(self):
        llm.complete = lambda *a, **k: (_ for _ in ()).throw(llm.LLMUnavailable("night budget used up"))
        reply = self.a.handle("show me the wiki one")
        self.assertIn("type a command", reply.lower())
        self.assertIn("show %d" % self.n_wiki, reply)
        self.assertNotIn("Daily list", reply)
        self.assertEqual(self.store.item(self.wiki)["status"], "pending")

    def test_invalid_item_numbers_from_the_llm_are_not_executed(self):
        self.mock({"confidence": "high", "actions": [{"do": "yes", "numbers": [99]}]})
        reply = self.a.handle("approve the last one")
        self.assertIn("not on today's list", reply)
        self.assertEqual(self.store.item(self.wiki)["status"], "pending")
        self.assertEqual(self.store.item(self.tip)["status"], "pending")

    def test_free_form_llm_text_is_never_executed(self):
        self.mock("Sure, I approved everything and published the wiki.")
        reply = self.a.handle("just do it")
        self.assertIn("not sure", reply.lower())
        self.assertEqual(self.store.item(self.wiki)["status"], "pending")
        self.assertEqual(self.store.item(self.tip)["status"], "pending")

    def test_confirmation_buttons_are_handled_by_the_engine(self):
        self.mock({"confidence": "high", "actions": [{"do": "no", "numbers": [self.n_tip]}]})
        self.a.handle("skip that")
        # Engine has its own Approvals; drive confirm through this instance's store via a fresh engine sharing the store.
        eng = runner.Engine(self.store, self.door, None, None, None)
        # Copy the pending confirmation onto the engine path by using the same store key.
        self.assertTrue(self.store.get("nl_pending"))
        reply = eng.button("cn:1")
        self.assertIn("left it", reply.lower())
        self.assertEqual(self.store.item(self.tip)["status"], "pending")


if __name__ == "__main__":
    unittest.main()

