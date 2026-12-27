"""Owner @tag reposts: detect Pixin tags from PIXIN_OWNER_X_HANDLE, retweet via X API v2, 1-tap Telegram, auto/off modes."""
import contextlib
import io
import json
import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pixin"))
import night_fakes as nf  # noqa: E402
import test_night as T  # noqa: E402
import test_xpost as XP  # noqa: E402
from night import owner_repost, xpost  # noqa: E402

OAUTH2 = XP.OAUTH2
POSTING = dict(OAUTH2)


class FakeRepostHTTP:
    def __init__(self):
        self.calls = []
        self.user_id = "4242"
        self.fail_once = None

    def __call__(self, req, timeout=None):
        headers = {k.lower(): v for k, v in req.header_items()}
        body = req.data or b""
        self.calls.append({"url": req.full_url, "headers": headers, "body": body, "method": req.get_method()})
        if "/oauth2/token" in req.full_url:
            return XP.FakeResp({"access_token": "at-live-0123456789", "refresh_token": "rt-rot-0123456789", "expires_in": 7200})
        if self.fail_once:
            code = self.fail_once
            self.fail_once = None
            raise urllib.error.HTTPError(req.full_url, code, "no", {}, io.BytesIO(b'{"title":"Unauthorized"}'))
        if req.full_url.rstrip("/").endswith("/users/me"):
            return XP.FakeResp({"data": {"id": self.user_id, "username": "pixelsdojo"}})
        if "/retweets" in req.full_url:
            return XP.FakeResp({"data": {"retweeted": True}})
        return XP.FakeResp({"data": {"id": "9001", "text": "ok"}})


class DetectTests(unittest.TestCase):
    def test_defaults_and_tag_match_are_case_insensitive(self):
        self.assertEqual(owner_repost.owner_handle({}), "lizzylizzysims")
        self.assertEqual(owner_repost.pixin_handle({}), "pixelsdojo")
        self.assertTrue(owner_repost.tags_handle("hello @PixelsDojo please", "pixelsdojo"))
        self.assertFalse(owner_repost.tags_handle("hello @pixels_online", "pixelsdojo"))

    def test_only_the_owner_tagging_pixin_is_eligible(self):
        owner = {"id": "1", "text": "gm @pixelsdojo look at this farm", "handle": "lizzylizzysims"}
        reply = {"id": "2", "text": "@pixelsdojo can you share this?", "handle": "lizzylizzysims"}
        other = {"id": "3", "text": "gm @pixelsdojo", "handle": "farmqueen"}
        rt = {"id": "4", "text": "RT @lizzylizzysims: gm @pixelsdojo", "handle": "lizzylizzysims"}
        plain = {"id": "5", "text": "just a farm photo", "handle": "lizzylizzysims"}
        self.assertTrue(owner_repost.eligible(owner))
        self.assertTrue(owner_repost.eligible(reply))
        self.assertFalse(owner_repost.eligible(other))
        self.assertFalse(owner_repost.eligible(rt))
        self.assertFalse(owner_repost.eligible(plain))


class RepostApiTests(T.Env):
    def test_repost_tweet_calls_users_me_then_retweets_with_oauth2(self):
        http = FakeRepostHTTP()
        self.assertTrue(xpost.repost_tweet("1112223334445556667", env=OAUTH2, store=self.store, opener=http))
        urls = [c["url"] for c in http.calls]
        self.assertTrue(any(u.endswith("/users/me") for u in urls), urls)
        rt = [c for c in http.calls if "/retweets" in c["url"]]
        self.assertEqual(len(rt), 1)
        self.assertEqual(rt[0]["url"], "https://api.x.com/2/users/4242/retweets")
        self.assertEqual(json.loads(rt[0]["body"].decode())["tweet_id"], "1112223334445556667")
        self.assertEqual(rt[0]["headers"].get("authorization"), "Bearer at-init-0123456789")
        self.assertEqual(self.store.get(xpost.USER_STORE), "4242")

    def test_repost_refreshes_once_on_401(self):
        http = FakeRepostHTTP()
        http.fail_once = 401
        env = dict(OAUTH2)
        self.assertTrue(xpost.repost_tweet("99", env=env, store=self.store, opener=http))
        self.assertTrue(any("/oauth2/token" in c["url"] for c in http.calls))


class ScanAndTelegramTests(T.Env):
    DAY = "2026-11-18"

    def setUp(self):
        super().setUp()
        os.environ["PIXIN_NIGHT_NOW"] = T.at(self.DAY, 10, 0).isoformat()
        os.environ["XFLUX_API_KEY"] = nf.XFLUX_KEY
        self.eng = self.engine()
        self.http = FakeRepostHTTP()
        self.xsrv["owner_tweets"] = [
            {"id": "8001", "text": "New guide for the floating backpack @PixelsDojo", "created_at": "2026-11-18T08:00:00Z",
             "like_count": 12, "user": {"username": "lizzylizzysims"}},
            {"id": "8002", "text": "RT @someone: hello @pixelsdojo", "created_at": "2026-11-18T08:10:00Z"},
            {"id": "8003", "text": "gm farmers, no tag here", "created_at": "2026-11-18T08:20:00Z"},
            {"id": "8004", "text": "@pixelsdojo sharing my event walkthrough", "created_at": "2026-11-18T08:30:00Z",
             "user": {"username": "lizzylizzysims"}},
        ]

    def scan(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return owner_repost.scan(self.store, self.xf(self.DAY), self.door, self.bot(), log=lambda m: None,
                                     now=T.at(self.DAY, 10, 0),
                                     env=dict(os.environ, **POSTING), poster=xpost.Poster(POSTING, opener=self.http, store=self.store))

    def test_scan_uses_one_xflux_call_and_ignores_retweets_and_untagged_posts(self):
        self.door_state["settings"] = {"publish_mode": "approval"}
        n = self.scan()
        self.assertEqual(n, 2)
        calls = [c for c in self.xsrv["calls"] if "lizzylizzysims" in c]
        self.assertEqual(len(calls), 1)
        texts = [m["text"] for m in self.tg["sent"]]
        self.assertTrue(any("8001" in t or "status/8001" in t for t in texts), texts)
        markup = json.loads([m["markup"] for m in self.tg["sent"] if m.get("markup")][0])
        labels = [b["text"] for b in markup["inline_keyboard"][0]]
        self.assertEqual(labels, ["Repost now", "Skip"])

    def test_already_seen_ids_are_never_offered_twice(self):
        self.door_state["settings"] = {"publish_mode": "approval"}
        self.assertEqual(self.scan(), 2)
        self.tg["sent"].clear()
        self.assertEqual(self.scan(), 0)
        self.assertEqual(self.tg["sent"], [])

    def test_repost_now_button_retweets_and_confirms(self):
        self.door_state["settings"] = {"publish_mode": "approval"}
        for k, v in POSTING.items():
            os.environ[k] = v
        self.scan()
        self.tg["queue"].append({"update_id": 901, "callback_query": {"id": "cb-rt", "data": "rt:8001",
                                                                      "message": {"chat": {"id": int(nf.TG_CHAT)}}}})
        orig = xpost.repost_tweet

        def fake(tid, env=None, store=None, opener=None, poster=None):
            return orig(tid, env=POSTING, store=self.store, opener=self.http)

        xpost.repost_tweet = fake
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.eng.poll_once(timeout=0)
        finally:
            xpost.repost_tweet = orig
        self.assertTrue(any("/retweets" in c["url"] for c in self.http.calls), self.http.calls)
        self.assertTrue(any("Reposted:" in m["text"] and "8001" in m["text"] for m in self.tg["sent"]), [m["text"] for m in self.tg["sent"]])

    def test_skip_button_does_not_repost(self):
        self.door_state["settings"] = {"publish_mode": "approval"}
        self.scan()
        reply = self.eng.button("rk:8001")
        self.assertIn("Skipped", reply)
        self.assertFalse(any("/retweets" in c["url"] for c in self.http.calls))

    def test_auto_mode_reposts_at_once_when_x_posting_is_on(self):
        self.door_state["settings"] = {"publish_mode": "auto"}
        for k, v in POSTING.items():
            os.environ[k] = v
        orig = xpost.repost_tweet

        def fake(tid, env=None, store=None, opener=None, poster=None):
            return orig(tid, env=POSTING, store=self.store, opener=self.http)

        xpost.repost_tweet = fake
        try:
            n = self.scan()
        finally:
            xpost.repost_tweet = orig
        self.assertEqual(n, 2)
        self.assertEqual(len([c for c in self.http.calls if "/retweets" in c["url"]]), 2)
        self.assertTrue(any(m["text"].startswith("Reposted:") for m in self.tg["sent"]))
        self.assertFalse(any(m.get("markup") for m in self.tg["sent"]))

    def test_off_mode_notifies_without_reposting(self):
        self.door_state["settings"] = {"publish_mode": "off"}
        n = self.scan()
        self.assertEqual(n, 2)
        self.assertTrue(any("Reposting is off" in m["text"] for m in self.tg["sent"]))
        self.assertFalse(any("/retweets" in c["url"] for c in self.http.calls))
        self.assertFalse(any(m.get("markup") for m in self.tg["sent"]))


if __name__ == "__main__":
    unittest.main()
