"""Suggested edits to existing wiki pages (night step "suggestions"): at most 3, summaries first, then thin pages (Beginner first); nothing is ever applied by Pixin."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import llm, suggest, writer  # noqa: E402

TEXT = "Honey comes from bees. Each hive makes five jars a day when a flower grows nearby and the farmer waits."


def page(slug, title, summary="", words=300, diff="Intermediate"):
    return {"slug": slug, "title": title, "summary": summary, "words": words, "difficulty": diff}


class StubDoor:
    def __init__(self, pages, existing=()):
        self.pages, self.existing, self.sent = pages, list(existing), []

    def all_pages(self):
        return self.pages

    def list_suggestions(self):
        return {"suggestions": self.existing}

    def page(self, slug):
        return {"text": TEXT, "truncated": False}

    def lookup(self, q):
        return {"found": True, "answer": "Honey hives make 5 jars a day."}

    def create_suggestion(self, body):
        self.sent.append(body)
        return {"ok": True}


class SuggestTests(T.Env):
    def setUp(self):
        super().setUp()
        self.orig_fns = (llm.complete, writer.ai_check)
        self.reply = "Honey: where it comes from and how many jars a hive makes."
        llm.complete = lambda system, user, **k: {"text": self.reply, "provider": "p1", "model": "m"}
        writer.ai_check = lambda *a, **k: {"ok": True, "readable": True, "problems": [], "checker": "p2/m"}
        self.logs = []

    def tearDown(self):
        llm.complete, writer.ai_check = self.orig_fns
        super().tearDown()

    def run_it(self, door):
        return suggest.run(door, self.store, self.logs.append, "2026-11-24")

    def test_order_summaries_first_then_thin_beginner_first(self):
        pages = [page("thin-int", "Thin int", "A fine summary that is long enough to count here.", 50), page("nosum2", "No sum 2", "", 400), page("thin-beg", "Thin beg", "A fine summary that is long enough to count here.", 90, "Beginner"),
                 page("nosum1", "No sum 1", "", 100), page("ok", "Fine page", "A fine summary that is long enough to count here.", 900)]
        order = [(k, p["slug"]) for k, p in suggest.candidates(pages)]
        self.assertEqual(order, [("summary", "nosum1"), ("summary", "nosum2"), ("insert", "thin-beg"), ("insert", "thin-int")])

    def test_at_most_three_a_night_and_each_is_one_plain_line(self):
        door = StubDoor([page("p%d" % i, "Page %d" % i, "", 200) for i in range(6)])
        lines = self.run_it(door)
        self.assertEqual(len(lines), 3)
        self.assertEqual(len(door.sent), 3)
        for b in door.sent:
            self.assertEqual(b["kind"], "summary")
            self.assertTrue(40 <= len(b["summary"]) <= 160)
        self.assertTrue(all("Suggested edit" in l and "#" not in l for l in lines))

    def test_a_decided_or_waiting_suggestion_is_not_made_again_and_nothing_repeats_next_night(self):
        door = StubDoor([page("a", "A", ""), page("b", "B", "")], existing=[{"slug": "a", "kind": "summary", "status": "rejected"}])
        self.assertEqual(len(self.run_it(door)), 1)
        self.assertEqual(door.sent[0]["slug"], "b")
        self.assertEqual(self.run_it(door), [])                                    # b was tried: not again

    def test_a_summary_with_an_invented_number_is_dropped(self):
        self.reply = "Honey: every hive makes 77 jars a day, says the wiki."
        door = StubDoor([page("a", "A", "")])
        self.assertEqual(self.run_it(door), [])
        self.assertEqual(door.sent, [])

    def test_a_thin_page_gets_a_paragraph_only_from_game_data_and_after_the_check(self):
        self.reply = "Each hive makes 5 jars a day, so a hive beside a flower gives honey every day."
        door = StubDoor([page("thin", "Thin page", "A fine summary that is long enough to count here.", 40, "Beginner")])
        lines = self.run_it(door)
        self.assertEqual(len(lines), 1)
        b = door.sent[0]
        self.assertEqual((b["kind"], b["slug"]), ("insert", "thin"))
        self.assertIn(b["anchor"], TEXT)
        writer.ai_check = lambda *a, **k: {"ok": False, "readable": True, "problems": ["claim not in facts"], "checker": "p2/m"}
        door2 = StubDoor([page("thin2", "Thin two", "A fine summary that is long enough to count here.", 40)])
        self.assertEqual(self.run_it(door2), [])

    def test_nothing_new_in_the_game_data_means_no_suggestion(self):
        self.reply = "NOTHING"
        door = StubDoor([page("thin", "Thin page", "A fine summary that is long enough to count here.", 40)])
        self.assertEqual(self.run_it(door), [])


if __name__ == "__main__":
    unittest.main()
