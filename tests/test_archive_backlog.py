"""One-off archive of old drafts and queued posts: explicit cutoff, backup first, keep cutoff-day work, idempotent, ledger untouched."""
import datetime
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import archive_backlog, ready  # noqa: E402

CUTOFF = "2026-12-27"
ENV = {"PIXIN_RUN_ONCE": "archive_backlog:2026-12-27"}


def utc(day, h, m=0):
    """A UTC timestamp for a South African local time (SAST = UTC+2)."""
    local = datetime.datetime(int(day[:4]), int(day[5:7]), int(day[8:10]), h, m)
    return (local - datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")


class ArchiveBacklogTests(T.Env):
    def add(self, day, slot, kind, platform, topic, text, status="pending", created=None, decided=None, payload=None):
        iid = self.store.add_item(day, slot, kind, platform, topic, text, payload=payload)
        if created:
            self.store.exec("UPDATE items SET created = ? WHERE id = ?", (created, iid))
        if status != "pending":
            self.store.set_status(iid, status)
        if decided:
            self.store.exec("UPDATE items SET decided = ? WHERE id = ?", (decided, iid))
        return iid

    def test_cutoff_is_required_and_never_defaults_to_today(self):
        self.assertIsNone(archive_backlog.parse_cutoff(""))
        self.assertIsNone(archive_backlog.cutoff_from_run_once("archive_backlog"))
        self.assertEqual(archive_backlog.cutoff_from_run_once("archive_backlog:2026-12-27"), CUTOFF)
        self.assertEqual(archive_backlog.cutoff_from_run_once("archive_backlog:2026-12-27:2"), CUTOFF)
        with self.assertRaises(ValueError):
            archive_backlog.resolve_cutoff({})
        with self.assertRaises(ValueError):
            archive_backlog.resolve_cutoff({"PIXIN_RUN_ONCE": "archive_backlog"})
        logs = []
        old = self.add("2026-12-02", "daily", "post", "X", "old", "gm old", status="approved",
                       created=utc("2026-12-02", 10), decided=utc("2026-12-02", 11))
        self.assertEqual(archive_backlog.run(self.store, logs.append, env={}), 1)
        self.assertEqual(self.store.item(old)["status"], "approved")
        self.assertTrue(any("explicit cutoff" in line for line in logs))

    def test_sast_early_morning_created_on_the_cutoff_day_is_kept(self):
        # 00:30 SAST on 27 Dec is 22:30 UTC on 26 Dec: a UTC date check would wrongly archive it
        self.assertEqual(archive_backlog.sast_day("2026-12-26 22:30:00"), "2026-12-27")
        self.assertEqual(archive_backlog.sast_day("2026-12-26 21:30:00"), "2026-12-26")

    def test_archives_old_queues_keeps_cutoff_day_and_does_not_mark_posted_or_touch_the_ledger(self):
        old_pending = self.add("2026-12-02", "daily", "post", "X", "old pending", "gm old pending",
                               created=utc("2026-12-02", 9))
        old_approved = self.add("2026-12-02", "thread", "thread", "X", "early December thread", "gm old thread",
                                status="approved", created=utc("2026-12-02", 9), decided=utc("2026-12-02", 10))
        old_wiki = self.add("2026-12-10", "news_wiki", "wiki_article", "wiki", "wiki: old", "Old wiki",
                            created=utc("2026-12-10", 9))
        catchup_today = self.add(CUTOFF, "catchup", "news", "X", "catch-up shop bundles", "gm catchup",
                                 created=utc(CUTOFF, 11))
        mention_today = self.add("2026-12-20", "mention", "mention_reply", "X", "mention reply @player", "thanks",
                                 created=utc(CUTOFF, 0, 30), payload={"reply_to": "555"})
        neon = self.add(CUTOFF, "daily", "post", "X", "Neon Pass", "gm neon pass", status="approved",
                        created=utc(CUTOFF, 12), decided=utc(CUTOFF, 13))
        approved_today_old_day = self.add("2026-12-20", "news", "news", "X", "approved today", "gm approved today",
                                          status="approved", created=utc("2026-12-20", 9), decided=utc(CUTOFF, 14))
        already_posted = self.add("2026-12-01", "daily", "post", "X", "already posted", "gm posted",
                                  status="posted", created=utc("2026-12-01", 9), decided=utc("2026-12-01", 10))
        self.store.add_ledger("2026-12-02", "X", "", "early December thread", item_id=old_approved, source="approved")
        self.store.add_article("old article", "owner text " * 40, [])
        old_article = self.store.one("SELECT id FROM articles ORDER BY id DESC")["id"]
        self.store.exec("UPDATE articles SET created = ? WHERE id = ?", (utc("2026-12-10", 9), old_article))
        self.store.add_article("today article", "owner text today " * 40, [])
        today_article = self.store.one("SELECT id FROM articles ORDER BY id DESC")["id"]
        self.store.exec("UPDATE articles SET created = ? WHERE id = ?", (utc(CUTOFF, 15), today_article))
        self.store.exec("INSERT INTO mention_replies (tweet_id, handle, text, reply, language, status, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        ("555", "player", "hi", "thanks", "en", "queued", utc(CUTOFF, 0, 30)))
        self.store.exec("INSERT INTO mention_replies (tweet_id, handle, text, reply, language, status, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        ("111", "old", "hi", "thanks", "en", "queued", utc("2026-12-10", 9)))
        ready.write(self.store)
        ledger_before = self.store.one("SELECT COUNT(*) AS n FROM ledger")["n"]
        items_before = self.store.one("SELECT COUNT(*) AS n FROM items")["n"]
        logs = []
        self.assertEqual(archive_backlog.run(self.store, logs.append, env=ENV, ready_path=ready.FILE), 0)
        joined = "\n".join(logs)
        self.assertIn("backup:", joined)
        self.assertIn("archived items:", joined)
        self.assertIn("kept items:", joined)
        backup = [line.split("backup: ", 1)[1] for line in logs if line.startswith("backup: ")][0]
        self.assertTrue(os.path.isfile(backup))
        con = sqlite3.connect(backup)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM items").fetchone()[0], items_before)
        con.close()
        self.assertEqual(self.store.item(old_pending)["status"], "archived")
        self.assertEqual(self.store.item(old_approved)["status"], "archived")
        self.assertEqual(self.store.item(old_wiki)["status"], "archived")
        self.assertEqual(self.store.item(catchup_today)["status"], "pending")
        self.assertEqual(self.store.item(mention_today)["status"], "pending")
        self.assertEqual(self.store.item(neon)["status"], "approved")
        self.assertEqual(self.store.item(approved_today_old_day)["status"], "approved")
        self.assertEqual(self.store.item(already_posted)["status"], "posted")
        self.assertEqual(self.store.one("SELECT status FROM articles WHERE id = ?", (old_article,))["status"], "archived")
        self.assertEqual(self.store.one("SELECT status FROM articles WHERE id = ?", (today_article,))["status"], "new")
        self.assertEqual(self.store.one("SELECT status FROM mention_replies WHERE tweet_id = '555'")["status"], "queued")
        self.assertEqual(self.store.one("SELECT status FROM mention_replies WHERE tweet_id = '111'")["status"], "archived")
        self.assertEqual(self.store.one("SELECT COUNT(*) AS n FROM ledger")["n"], ledger_before)
        self.assertEqual(self.store.one("SELECT COUNT(*) AS n FROM items")["n"], items_before)
        self.assertEqual(self.store.one("SELECT COUNT(*) AS n FROM items WHERE status = 'posted'")["n"], 1)
        with open(ready.FILE, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("gm neon pass", text)
        self.assertNotIn("gm old thread", text)
        # idempotent: a second run archives nothing more
        logs2 = []
        self.assertEqual(archive_backlog.run(self.store, logs2.append, env=ENV, ready_path=ready.FILE), 0)
        self.assertIn("archived items: 0", "\n".join(logs2))
        self.assertEqual(self.store.item(neon)["status"], "approved")
        self.assertEqual(self.store.one("SELECT COUNT(*) AS n FROM ledger")["n"], ledger_before)


if __name__ == "__main__":
    unittest.main()
