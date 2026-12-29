"""Auto-posting to X: off by default; daytime window, gap and daily cap; threads as replies; one retry then a plain message; no double posts; wiki-article shares never."""
import base64
import datetime
import io
import json
import os
import sys
import unittest
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import test_night as T  # noqa: E402
from night import calendar, ready, xpost  # noqa: E402

ENV = {"X_POSTING": "on", "X_API_KEY": "k-0123456789", "X_API_SECRET": "s-0123456789", "X_ACCESS_TOKEN": "t-0123456789", "X_ACCESS_TOKEN_SECRET": "ts-0123456789"}
OAUTH2 = {"X_POSTING": "on", "X_CLIENT_ID": "cid-0123456789", "X_REFRESH_TOKEN": "rt-seed-0123456789", "X_ACCESS_TOKEN": "at-init-0123456789"}
OAUTH2_SECRET = dict(OAUTH2, X_CLIENT_SECRET="cs-0123456789")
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
        self.assertEqual(x.sent, [("gm @pixels_online one\nuse code: DOJO", None)])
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
        self.assertEqual([t for t, _ in x.sent], ["gm @pixels_online post 0\nuse code: DOJO", "gm @pixels_online post 1\nuse code: DOJO", "gm @pixels_online post 2\nuse code: DOJO"])
        self.assertEqual(self.tick(at(9, 0, day=26), x), "posted")             # next day

    def test_a_stale_approved_item_is_not_posted_when_a_fresh_one_is_waiting(self):
        """Ready to post moves approvals older than STALE_DAYS into Not posted, and posted all leaves those there.
        Auto-posting must skip that backlog and take the fresh approval instead."""
        stale = self.item("old", "gm @pixels_online old december thread", kind="thread", topic="early December thread")
        stale_when = datetime.datetime(2026, 11, 25, 10, 0, tzinfo=UTC) - datetime.timedelta(days=ready.STALE_DAYS + 1)
        self.store.exec("UPDATE items SET decided = ? WHERE id = ?", (stale_when.strftime("%Y-%m-%d %H:%M:%S"), stale))
        fresh = self.item("neon", "gm @pixels_online neon pass", topic="Neon Pass")
        fresh_when = datetime.datetime(2026, 11, 25, 10, 0, tzinfo=UTC)
        self.store.exec("UPDATE items SET decided = ? WHERE id = ?", (fresh_when.strftime("%Y-%m-%d %H:%M:%S"), fresh))
        x = FakeX()
        picked = xpost.due_item(self.store, at(12, 0), calendar.now_sast(datetime.datetime.fromtimestamp(at(12, 0), UTC)))
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], fresh, "auto-posting picked the stale backlog item instead of the fresh approval")
        self.assertEqual(self.tick((12, 0), x), "posted")
        self.assertEqual(x.sent, [("gm @pixels_online neon pass\nuse code: DOJO", None)])
        self.assertEqual(self.store.item(stale)["status"], "approved")
        self.assertEqual(self.store.item(fresh)["status"], "posted")
        x2 = FakeX()
        self.assertEqual(self.tick((14, 1), x2), "")                             # the stale leftover is still not auto-posted
        self.assertEqual(x2.sent, [])
        self.assertEqual(self.store.item(stale)["status"], "approved")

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
        self.assertEqual([t for t, _ in x.sent], ["gm @pixels_online one", "two", "three\nuse code: DOJO"])   # tweet 1 was not posted again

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

    def test_oauth2_env_also_posts_and_incomplete_oauth2_stays_off(self):
        self.item("a", "gm @pixels_online one")
        x = FakeX()
        self.assertEqual(xpost.missing({}), ["X_CLIENT_ID", "X_REFRESH_TOKEN"])
        self.assertEqual(xpost.missing(dict(OAUTH2, X_REFRESH_TOKEN="")), ["X_REFRESH_TOKEN"])
        self.assertEqual(xpost.missing(ENV), [])
        self.assertEqual(xpost.tick(self.store, self.said.append, self.logs.append, now_utc=at(12), poster=x, env=dict(OAUTH2, X_CLIENT_ID="")), "")
        self.assertEqual(x.sent, [])
        self.assertEqual(xpost.tick(self.store, self.said.append, self.logs.append, now_utc=at(12), poster=x, env=OAUTH2), "posted")
        self.assertEqual(x.sent, [("gm @pixels_online one\nuse code: DOJO", None)])


class FakeResp:
    def __init__(self, payload):
        self._payload = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload).encode()

    def read(self, n=-1):
        return self._payload if n is None or n < 0 else self._payload[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeXHTTP:
    """Stand-in for urllib.request.urlopen: records every request, never talks to X."""

    def __init__(self):
        self.calls = []
        self.tweet_queue = []                                                # statuses to raise before a success; empty = always succeed
        self.refresh_n = 0
        self.access_token = "at-live-0123456789"
        self.refresh_token = "rt-rot-0123456789"
        self.expires_in = 7200
        self.tweet_id = "9001"
        self.echo_auth_on_error = False
        self.refresh_error = None

    def __call__(self, req, timeout=None):
        headers = {k.lower(): v for k, v in req.header_items()}
        body = req.data or b""
        self.calls.append({"url": req.full_url, "headers": headers, "body": body, "method": req.get_method()})
        if "/oauth2/token" in req.full_url:
            if self.refresh_error:
                raw = self.refresh_error[1]
                raise urllib.error.HTTPError(req.full_url, self.refresh_error[0], "no", {}, io.BytesIO(raw if isinstance(raw, bytes) else raw.encode()))
            self.refresh_n += 1
            return FakeResp({"access_token": self.access_token, "refresh_token": self.refresh_token, "expires_in": self.expires_in, "token_type": "bearer"})
        if self.tweet_queue:
            code = self.tweet_queue.pop(0)
            raw = ("denied " + headers.get("authorization", "")).encode() if self.echo_auth_on_error else b'{"title":"Unauthorized"}'
            raise urllib.error.HTTPError(req.full_url, code, "no", {}, io.BytesIO(raw))
        return FakeResp({"data": {"id": self.tweet_id, "text": "ok"}})

    def tweets(self):
        return [c for c in self.calls if c["url"] == xpost.API]

    def refreshes(self):
        return [c for c in self.calls if "/oauth2/token" in c["url"]]


class OAuth2PosterTests(T.Env):
    def setUp(self):
        super().setUp()
        self.http = FakeXHTTP()
        self.now = 1_700_000_000.0

    def poster(self, env=None, store=None):
        return xpost.Poster(env or OAUTH2, opener=self.http, store=self.store if store is None else store, now=lambda: self.now)

    def form(self, call):
        return {k: v[0] for k, v in urllib.parse.parse_qs(call["body"].decode()).items()}

    def test_posts_with_bearer_access_token(self):
        tid = self.poster().tweet("gm @pixels_online one")
        self.assertEqual(tid, "9001")
        self.assertEqual(len(self.http.tweets()), 1)
        self.assertEqual(self.http.refreshes(), [])
        h = self.http.tweets()[0]["headers"]
        self.assertEqual(h.get("authorization"), "Bearer at-init-0123456789")
        self.assertEqual(h.get("content-type"), "application/json")
        self.assertNotIn("oauth_signature", h.get("authorization", "").lower())

    def test_refreshes_when_there_is_no_access_token(self):
        env = dict(OAUTH2)
        env.pop("X_ACCESS_TOKEN")
        tid = self.poster(env).tweet("gm hello")
        self.assertEqual(tid, "9001")
        self.assertEqual(len(self.http.refreshes()), 1)
        self.assertEqual(self.http.tweets()[0]["headers"].get("authorization"), "Bearer at-live-0123456789")

    def test_public_client_sends_client_id_in_the_form_body(self):
        env = dict(OAUTH2)
        env.pop("X_ACCESS_TOKEN")
        self.poster(env).tweet("gm hello")
        call = self.http.refreshes()[0]
        self.assertEqual(call["headers"].get("content-type"), "application/x-www-form-urlencoded")
        self.assertFalse(call["headers"].get("authorization", "").startswith("Basic "))
        form = self.form(call)
        self.assertEqual(form["grant_type"], "refresh_token")
        self.assertEqual(form["refresh_token"], "rt-seed-0123456789")
        self.assertEqual(form["client_id"], "cid-0123456789")

    def test_confidential_client_sends_http_basic_auth(self):
        env = dict(OAUTH2_SECRET)
        env.pop("X_ACCESS_TOKEN")
        self.poster(env).tweet("gm hello")
        call = self.http.refreshes()[0]
        want = "Basic " + base64.b64encode(b"cid-0123456789:cs-0123456789").decode()
        self.assertEqual(call["headers"].get("authorization"), want)
        form = self.form(call)
        self.assertEqual(form["grant_type"], "refresh_token")
        self.assertEqual(form["refresh_token"], "rt-seed-0123456789")
        self.assertNotIn("client_id", form)
        self.assertNotIn("client_secret", form)

    def test_rotated_refresh_token_is_kept_and_used_after_a_restart(self):
        env = dict(OAUTH2)
        env.pop("X_ACCESS_TOKEN")
        self.poster(env).tweet("gm first")
        saved = json.loads(self.store.get(xpost.STORE_KEY))
        self.assertEqual(saved["refresh_token"], "rt-rot-0123456789")
        self.assertEqual(saved["access_token"], "at-live-0123456789")
        self.assertEqual(saved["seed_fp"], xpost._fingerprint("rt-seed-0123456789"))
        self.assertNotIn("rt-seed-0123456789", saved["seed_fp"])
        self.http.calls.clear()
        self.http.access_token = "at-second-0123456789"
        self.http.refresh_token = "rt-rot2-0123456789"
        self.now += 8000                                                     # stored access token has expired
        self.poster(env).tweet("gm second")                                  # a new Poster: like a restart
        form = self.form(self.http.refreshes()[0])
        self.assertEqual(form["refresh_token"], "rt-rot-0123456789")         # the rotated one, not the stale env seed
        self.assertEqual(self.http.tweets()[0]["headers"].get("authorization"), "Bearer at-second-0123456789")
        saved = json.loads(self.store.get(xpost.STORE_KEY))
        self.assertEqual(saved["refresh_token"], "rt-rot2-0123456789")

    def test_a_new_refresh_token_in_the_env_reseeds(self):
        env = dict(OAUTH2)
        env.pop("X_ACCESS_TOKEN")
        self.poster(env).tweet("gm first")
        self.http.calls.clear()
        env = dict(env, X_REFRESH_TOKEN="rt-new-owner-0123456789")
        self.http.access_token = "at-reseed-0123456789"
        self.http.refresh_token = "rt-after-reseed-0123456789"
        self.poster(env).tweet("gm after re-auth")
        form = self.form(self.http.refreshes()[0])
        self.assertEqual(form["refresh_token"], "rt-new-owner-0123456789")
        saved = json.loads(self.store.get(xpost.STORE_KEY))
        self.assertEqual(saved["seed_fp"], xpost._fingerprint("rt-new-owner-0123456789"))
        self.assertEqual(saved["refresh_token"], "rt-after-reseed-0123456789")

    def test_401_refreshes_once_and_retries_the_tweet_once(self):
        self.http.tweet_queue = [401]
        tid = self.poster().tweet("gm retry me")
        self.assertEqual(tid, "9001")
        self.assertEqual(len(self.http.tweets()), 2)
        self.assertEqual(len(self.http.refreshes()), 1)
        self.assertEqual(self.http.tweets()[0]["headers"].get("authorization"), "Bearer at-init-0123456789")
        self.assertEqual(self.http.tweets()[1]["headers"].get("authorization"), "Bearer at-live-0123456789")

    def test_a_second_401_is_not_retried_again(self):
        self.http.tweet_queue = [401, 401]
        with self.assertRaises(xpost.XError) as got:
            self.poster().tweet("gm still no")
        self.assertEqual(got.exception.status, 401)
        self.assertEqual(len(self.http.tweets()), 2)
        self.assertEqual(len(self.http.refreshes()), 1)

    def test_expired_stored_access_token_is_refreshed_before_posting(self):
        env = dict(OAUTH2)
        env.pop("X_ACCESS_TOKEN")
        self.poster(env).tweet("gm first")
        self.http.calls.clear()
        self.now += 8000
        self.http.access_token = "at-fresh-0123456789"
        self.poster(env).tweet("gm later")
        self.assertEqual(len(self.http.refreshes()), 1)
        self.assertEqual(self.http.tweets()[0]["headers"].get("authorization"), "Bearer at-fresh-0123456789")

    def test_secrets_never_appear_in_errors_or_logs(self):
        secrets = ["at-init-0123456789", "rt-seed-0123456789", "cid-0123456789", "cs-0123456789", "at-live-0123456789", "rt-rot-0123456789"]
        self.http.echo_auth_on_error = True
        self.http.tweet_queue = [401, 401]
        with self.assertRaises(xpost.XError) as got:
            self.poster(OAUTH2_SECRET).tweet("gm secret")
        blob = str(got.exception)
        for s in secrets:
            self.assertNotIn(s, blob)
        self.http.tweet_queue = [402]
        self.http.echo_auth_on_error = True
        iid = self.store.add_item("2026-11-25", "a", "post", "X", "Honey tips", "gm @pixels_online one")
        self.store.set_status(iid, "approved")
        said, logs = [], []
        env = dict(OAUTH2_SECRET)
        poster = self.poster(env)
        self.assertEqual(xpost.tick(self.store, said.append, logs.append, now_utc=datetime.datetime(2026, 11, 25, 10, 0, tzinfo=UTC).timestamp(), poster=poster, env=env), "retry")
        joined = "\n".join(said + logs)
        for s in secrets:
            self.assertNotIn(s, joined)
        self.http.refresh_error = (401, b"refresh_token=rt-seed-0123456789 client_secret=cs-0123456789")
        env = dict(OAUTH2_SECRET)
        env.pop("X_ACCESS_TOKEN")
        self.now += 8000                                                     # stored access token expired, so the refresh is attempted
        with self.assertRaises(xpost.XError) as got:
            self.poster(env).tweet("gm refresh fail")
        blob = str(got.exception)
        for s in secrets:
            self.assertNotIn(s, blob)
        self.assertIn("X_CLIENT_ID", xpost.reason_words(xpost.XError("no", 401, "oauth2"), OAUTH2))
        self.assertIn("four X keys", xpost.reason_words(xpost.XError("no", 401), ENV))

    def test_oauth1_still_posts_when_oauth2_vars_are_not_set(self):
        tid = xpost.Poster(ENV, opener=self.http, store=self.store, now=lambda: self.now).tweet("gm old app")
        self.assertEqual(tid, "9001")
        self.assertEqual(self.http.refreshes(), [])
        auth = self.http.tweets()[0]["headers"].get("authorization", "")
        self.assertTrue(auth.startswith("OAuth "))
        self.assertIn("oauth_consumer_key=", auth)
        self.assertNotIn(ENV["X_API_SECRET"], auth)
        self.assertNotIn(ENV["X_ACCESS_TOKEN_SECRET"], auth)

    def test_oauth2_wins_when_both_logins_are_set(self):
        env = dict(ENV, **OAUTH2)
        xpost.Poster(env, opener=self.http, store=self.store, now=lambda: self.now).tweet("gm both")
        self.assertEqual(self.http.tweets()[0]["headers"].get("authorization"), "Bearer at-init-0123456789")
        self.assertEqual(xpost.auth_mode(env), "oauth2")
        self.assertEqual(xpost.auth_mode(ENV), "oauth1")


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
