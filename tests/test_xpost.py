"""Auto-posting to X: off by default; daytime window, gap and daily cap; threads as replies; one retry then a plain message; no double posts; wiki-article shares never."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import calendar, ready, xpost  # noqa: E402

ENV = {"X_POSTING": "on", "X_API_KEY": "k-0123456789", "X_API_SECRET": "s-0123456789", "X_ACCESS_TOKEN": "t-0123456789", "X_ACCESS_TOKEN_SECRET": "ts-0123456789"}
UTC = datetime.timezone.utc


def at(h, m=0, day=25):
    """A moment that is h:m in South Africa on 25 Nov 2026 (SAST = UTC+2) -> unix time."""
    return datetime.datetime(2026, 11, day, h - 2, m, tzinfo=UTC).timestamp()


class FakeX:
    def __init__(self, fail=None):
        self.sent, self.fail, self.n = [], list(fail or []), 0

    def tweet(self, text, reply_to=None):
        if self.fail:
            f = self.fail.pop(0)
            if f:
                raise xpost.XError("boom", f)
        self.n += 1
        self.sent.append((text, reply_to))
        return "100%d" % self.n


class XPostTests(T.Env):
    DAY = "2026-11-25"

    def setUp(self):
        super().setUp()
        self.said, self.logs = [], []

    def item(self, slot, text, kind="post", platform="X", topic=None):
        iid = self.store.add_item(self.DAY, slot, kind, platform, topic or "topic " + slot, text)
        self.store.set_status(iid, "approved")
        return iid

    def tick(self, when, poster):
        return xpost.tick(self.store, self.said.append, self.logs.append, now_utc=at(*when) if isinstance(when, tuple) else when, poster=poster, env=ENV)

    def test_off_by_default_and_without_keys(self):
        self.item("a", "gm @pixels_online one")
        x = FakeX()
        self.assertEqual(xpost.tick(self.store, self.said.append, self.logs.append, now_utc=at(12), poster=x, env={}), "")
        self.assertEqual(xpost.tick(self.store, self.said.append, self.logs.append, now_utc=at(12), poster=x, env=dict(ENV, X_POSTING="off")), "")
        self.assertEqual(xpost.tick(self.store, self.said.append, self.logs.append, now_utc=at(12), poster=x, env=dict(ENV, X_API_KEY="")), "")
        self.assertEqual(x.sent, [])

    def test_posts_in_the_daytime_marks_posted_links_the_ledger_and_says_so(self):
        iid = self.item("a", "gm @pixels_online one")
        x = FakeX()
        self.assertEqual(self.tick((8, 59), x), "")                            # before the window
        self.assertEqual(self.tick((19, 0), x), "")                            # after it
        self.assertEqual(self.tick((12, 0), x), "posted")
        self.assertEqual(x.sent, [("gm @pixels_online one", None)])
        self.assertEqual(self.store.item(iid)["status"], "posted")
        row = self.store.one("SELECT link, source FROM ledger WHERE item_id = ? ORDER BY id DESC", (iid,))
        self.assertEqual(row["link"], "https://x.com/i/status/1001")
        self.assertEqual(self.said, ["Posted: topic a"])
        self.assertNotIn(iid, ready.ready_ids(self.store))                      # it left Ready to post
        self.assertEqual(self.tick((12, 5), x), "")                            # nothing more waiting

    def test_a_thread_is_replies_to_its_own_tweets_in_order(self):
        self.item("t", "gm @pixels_online one\n---\ntwo\n---\nthree https://www.pixelsdojo.xyz", kind="thread")
        x = FakeX()
        self.assertEqual(self.tick((10, 0), x), "posted")
        self.assertEqual([r for _, r in x.sent], [None, "1001", "1002"])

    def test_gap_daily_cap_and_oldest_first(self):
        for i in range(5):
            self.item("s%d" % i, "gm @pixels_online post %d" % i)
        x = FakeX()
        self.assertEqual(self.tick((9, 0), x), "posted")
        self.assertEqual(self.tick((10, 30), x), "")                           # less than 2 hours later
        self.assertEqual(self.tick((11, 1), x), "posted")
        self.assertEqual(self.tick((13, 5), x), "posted")
        self.assertEqual(self.tick((15, 10), x), "")                           # three today: the cap
        self.assertEqual([t for t, _ in x.sent], ["gm @pixels_online post 0", "gm @pixels_online post 1", "gm @pixels_online post 2"])
        self.assertEqual(self.tick(at(9, 0, day=26), x), "posted")             # next day

    def test_other_platforms_wiki_shares_and_unapproved_items_are_never_posted(self):
        self.item("fb", "A Facebook post", platform="Facebook")
        self.item("w", "gm new wiki article", kind="wiki_article")
        self.store.add_item(self.DAY, "p", "post", "X", "pending one", "gm pending")
        x = FakeX()
        self.assertEqual(self.tick((12, 0), x), "")
        self.assertEqual(x.sent, [])

    def test_one_retry_then_a_plain_message_and_the_item_stays_in_ready_to_post(self):
        iid = self.item("a", "gm @pixels_online one", topic="Honey tips")
        x = FakeX(fail=[402, 402])
        self.assertEqual(self.tick((12, 0), x), "retry")
        self.assertEqual(self.said, [])                                         # no message yet: it will try once more
        self.assertEqual(self.tick((12, 5), x), "")                             # not before 10 minutes
        self.assertEqual(self.tick((12, 11), x), "failed")
        self.assertEqual(len(self.said), 1)
        self.assertIn("Honey tips", self.said[0])
        self.assertIn("no credit", self.said[0])
        self.assertIn("stays in Ready to post", self.said[0])
        self.assertEqual(self.store.item(iid)["status"], "approved")
        self.assertIn(iid, ready.ready_ids(self.store))
        self.assertEqual(self.tick((16, 0), x), "")                             # it is never tried again by itself
        self.assertEqual(len(self.said), 1)

    def test_a_retry_that_works_posts_once_and_a_half_posted_thread_continues_without_doubling(self):
        self.item("t", "gm @pixels_online one\n---\ntwo\n---\nthree", kind="thread")
        x = FakeX(fail=[None, 429])                                              # tweet 1 ok, tweet 2 refused
        self.assertEqual(self.tick((10, 0), x), "retry")
        self.assertEqual(len(x.sent), 1)
        self.assertEqual(self.tick((10, 11), x), "posted")
        self.assertEqual([t for t, _ in x.sent], ["gm @pixels_online one", "two", "three"])   # tweet 1 was not posted again

    def test_oauth_header_is_the_documented_one(self):
        # the example from X's own documentation (signature base string for a POST with oauth params)
        env = {"X_API_KEY": "xvz1evFS4wEEPTGEFPHBog", "X_API_SECRET": "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw", "X_ACCESS_TOKEN": "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb",
               "X_ACCESS_TOKEN_SECRET": "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE"}
        h = xpost.oauth_header("POST", "https://api.twitter.com/1.1/statuses/update.json", env, nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", ts=1318622958,
                               extra={"status": "Hello Ladies + Gentlemen, a signed OAuth request!", "include_entities": "true"})
        self.assertIn('oauth_signature="hCtSmYh%2BiHYCEqBWrE7C7hYmtUk%3D"', h)                # the signature printed in X's documentation
        self.assertIn('oauth_consumer_key="xvz1evFS4wEEPTGEFPHBog"', h)
        self.assertIn('oauth_signature_method="HMAC-SHA1"', h)
        self.assertTrue(h.startswith("OAuth "))
        self.assertNotIn(env["X_API_SECRET"], h)


if __name__ == "__main__":
    unittest.main()


class LinkPolicy(unittest.TestCase):
    def test_which_slots_get_a_link(self):
        from night import rules
        for slot in ("companion_promo", "nft_promo", "wiki_article_1", "wiki_article_2", "ama_recap_1", "community_x", "community_roundup"):
            self.assertTrue(rules.link_allowed(slot), slot)
        for slot in ("daily", "hints_or_board", "beginner_tip", "creator_spotlight", "week_ahead", "news_1", "news_extra_1"):
            self.assertFalse(rules.link_allowed(slot), slot)

    def test_a_tip_loses_every_link_and_a_promo_keeps_one_in_the_last_tweet(self):
        from night import rules
        tip = "gm Hives make 5 jars a day. https://www.pixelsdojo.xyz/pages/honey"
        self.assertNotIn("http", rules.normalize(tip, allow_link=False))
        promo = "gm Try the Companion https://www.pixelsdojo.xyz/companion\n---\nIt knows the game data."
        out = rules.split_thread(rules.normalize(promo))
        self.assertNotIn("http", out[0])
        self.assertIn("https://www.pixelsdojo.xyz/companion", out[-1])


class MakePostLinks(T.Env):
    def test_the_daily_tip_is_written_without_a_link_and_the_item_has_no_link(self):
        from night import writer
        seen = {}
        orig = writer.make
        writer.make = lambda slot, instruction, facts, **k: (seen.update(k, instruction=instruction) or {"text": "gm tip @pixels_online", "writer": "p1/m", "checker": "p2/m", "flags": []})
        try:
            eng = self.engine()
            eng.prepare("2026-11-25")
            spec = {"topic": "wiki tip Honey", "link": "https://www.pixelsdojo.xyz/pages/honey", "facts": "f", "instruction": "Write ONE tip. End with the page address."}
            iid, _ = eng.make_post("2026-11-25", "daily", spec)
            self.assertFalse(seen["allow_link"])
            self.assertEqual(self.store.item(iid)["link"], "")
            iid2, _ = eng.make_post("2026-11-25", "nft_promo", dict(spec, link="https://www.pixelsdojo.xyz/merch"))
            self.assertTrue(seen["allow_link"])
            self.assertEqual(self.store.item(iid2)["link"], "https://www.pixelsdojo.xyz/merch")
        finally:
            writer.make = orig
