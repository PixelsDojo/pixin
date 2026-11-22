"""'Ready to post' can be cleared: posted N / posted all (Telegram) and the site's "Mark all as posted" button; posted items leave the file and are logged in the ledger;
approved items older than 7 days that were never marked move to a "Not posted" section."""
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
from night import approvals, ready, telegram  # noqa: E402


class PostedTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_AMA_FILE"] = os.path.join(self.tmp, "AMA waiting.md")
        self.a = approvals.Approvals(self.store, self.door, day_fn=lambda: self.DAY)
        self.store.put("list_day", self.DAY)
        self.ids = {}
        for slot, kind, platform, text, link in (("daily", "post", "X", "gm @pixels_online first post https://www.pixelsdojo.xyz/pages/a", "https://www.pixelsdojo.xyz/pages/a"),
                                                  ("hints", "post", "X", "gm @pixels_online second post", ""),
                                                  ("fb", "post", "Facebook", "A friendly Facebook post. #Pixels", "https://www.pixelsdojo.xyz/pages/b"),
                                                  ("thread", "thread", "X", "gm @pixels_online one\n---\ntwo\n---\nthree", "")):
            self.ids[slot] = self.store.add_item(self.DAY, slot, kind, platform, "topic " + slot, text, link=link, writer="p1/m", checker="p2/m")
        self.store.number_items(self.DAY)
        self.a.handle("yes all")

    def text(self):
        with open(ready.FILE) as fh:
            return fh.read()

    def test_the_headings_carry_a_stable_number_and_the_approval_reply_says_how_to_mark_posted(self):
        t = self.text()
        for iid in self.ids.values():
            self.assertIn("## #%d · " % iid, t)
        self.assertIn("posted all", t)                                                                    # the file itself says how to clear it
        self.store.exec("UPDATE items SET status = 'approved' WHERE id = ?", (self.ids["hints"],))
        reply = self.a.handle("yes all")                                                                  # nothing pending now
        self.assertNotIn("When you have posted", reply or "")

    def test_posted_n_removes_one_item_and_logs_it_in_the_ledger(self):
        first = self.ids["daily"]
        out = self.a.handle("posted %d" % first)
        self.assertIn("Marked as posted ✅ (1)", out)
        self.assertNotIn("## #%d · " % first, self.text())                                                 # gone from the file ...
        self.assertIn("## #%d · " % self.ids["hints"], self.text())                                        # ... the others stay
        self.assertEqual(self.store.item(first)["status"], "posted")
        led = [r for r in self.store.all("SELECT * FROM ledger WHERE source = 'posted'")]
        self.assertEqual([(r["date"], r["platform"], r["topic"], r["link"], r["item_id"]) for r in led],
                         [(self.DAY, "X", "topic daily", "https://www.pixelsdojo.xyz/pages/a", first)])                  # date, platform, topic, link
        self.assertTrue(self.store.covered("topic daily"))                                                 # Pixin knows it went out
        again = self.a.handle("posted %d" % first)
        self.assertIn("I could not find #%d" % first, again)                                                    # twice does nothing
        self.assertEqual(len(self.store.all("SELECT id FROM ledger WHERE source = 'posted'")), 1)
        self.assertIn("I could not find #99999", self.a.handle("posted 99999"))

    def test_posted_several_and_posted_all(self):
        out = self.a.handle("posted %d %d" % (self.ids["daily"], self.ids["fb"]))
        self.assertIn("Marked as posted ✅ (2)", out)
        t = self.text()
        self.assertNotIn("Facebook post", t)
        all_out = self.a.handle("posted all")
        self.assertIn("Marked as posted ✅ (2)", all_out)
        self.assertIn("Nothing waiting to be posted", self.text())
        self.assertEqual(sorted(r["platform"] for r in self.store.all("SELECT platform FROM ledger WHERE source = 'posted'")), ["Facebook", "X", "X", "X"])
        self.assertEqual(self.a.handle("posted all"), "Nothing is waiting to be posted.")
        self.assertEqual(self.store.approved_posts(), [])

    def test_a_pending_or_rejected_item_cannot_be_marked_posted(self):
        pid = self.store.add_item(self.DAY, "x", "post", "X", "pending one", "gm @pixels_online pending")
        self.assertIn("I could not find #%d" % pid, self.a.handle("posted %d" % pid))
        self.assertEqual(self.store.item(pid)["status"], "pending")

    def test_approved_items_older_than_7_days_move_to_not_posted_and_are_not_deleted(self):
        old = self.ids["hints"]
        self.store.exec("UPDATE items SET decided = ? WHERE id = ?", ((datetime.datetime.utcnow() - datetime.timedelta(days=8)).strftime("%Y-%m-%d %H:%M:%S"), old))
        ready.write(self.store)
        t = self.text()
        self.assertIn("# Not posted", t)
        self.assertGreater(t.index("## #%d · " % old), t.index("# Not posted"))                            # at the bottom
        for slot in ("daily", "fb", "thread"):
            self.assertLess(t.index("## #%d · " % self.ids[slot]), t.index("# Not posted"))
        self.assertIn("second post", t)                                                                   # still there, with its text
        self.assertEqual(self.store.item(old)["status"], "approved")                                       # not deleted, not changed
        # "posted all" marks what is waiting; the old one stays in Not posted ...
        out = self.a.handle("posted all")
        self.assertIn("Marked as posted ✅ (3)", out)
        self.assertIn("1 older approved item stay in 'Not posted'", out)
        self.assertIn("## #%d · " % old, self.text())
        # ... until the owner says she did post it
        self.assertIn("Marked as posted ✅ (1)", self.a.handle("posted %d" % old))
        self.assertNotIn("# Not posted", self.text())

    def test_the_site_button_marks_everything_waiting_and_the_site_is_told_what_waits(self):
        eng = self.engine()
        eng.xf = None
        self.assertEqual(len(eng.ready_posts()), 4)
        self.assertEqual({p["kind"] for p in eng.ready_posts()}, {"Post", "Facebook post", "Thread"})
        with contextlib.redirect_stdout(io.StringIO()):
            eng.sync_inbox()
        self.assertEqual(len(self.door_state["states"]["ready_posts"]), 4)
        self.door_state["inbox"].append({"id": 1, "kind": "posted", "ref": "all", "title": "", "text": "", "files": []})
        with contextlib.redirect_stdout(io.StringIO()):
            eng.sync_inbox()
            eng.sync_inbox()
        self.assertEqual(self.store.approved_posts(), [])
        self.assertTrue(any(m["text"].startswith('You pressed "Mark all as posted"') and "Marked as posted ✅ (4)" in m["text"] for m in self.tg["sent"]), [m["text"] for m in self.tg["sent"]])
        self.assertEqual(self.door_state["states"]["ready_posts"], [])                                     # the page shows nothing waiting any more
        self.assertEqual(len(self.store.all("SELECT id FROM ledger WHERE source = 'posted'")), 4)

    def test_the_command_is_parsed(self):
        self.assertEqual(telegram.parse_reply("posted 14"), ("posted", [14]))
        self.assertEqual(telegram.parse_reply("posted 14 15, 16"), ("posted", [14, 15, 16]))
        self.assertEqual(telegram.parse_reply("Posted ALL"), ("posted", "all"))
        self.assertEqual(telegram.parse_reply("posted"), ("unknown",))


if __name__ == "__main__":
    unittest.main()
