"""xflux: READ-ONLY access to X (third party). Base URL https://www.xfluxapi.com/api/v1, header `Authorization: Bearer <XFLUX_API_KEY>`.
A HARD cap of 25 calls a day (the plan is 1,000 a month), counted in the tracker BEFORE each call, whatever the call's result. Nothing here can
post, reply, like or follow: only GET requests exist in this client.

Confirmed in the spec: GET /users/<username>. The paths for a user's timeline, a tweet search and a single tweet are settings with sensible defaults
(XFLUX_PATH_TIMELINE, XFLUX_PATH_SEARCH, XFLUX_PATH_TWEET) because the docs could not be read when this was written; `PIXIN_RUN_ONCE=xflux_test` calls the
live API once and shows what came back, so a wrong path is visible at once instead of silently burning the cap.
The response parser does not assume one schema: it collects every object that looks like a tweet.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("XFLUX_BASE_URL", "https://www.xfluxapi.com/api/v1").rstrip("/")
DAILY_CAP = int(os.environ.get("XFLUX_DAILY_CAP", "25") or 25)
CAP_NAME = "xflux"
TIMEOUT = 25
UA = "node"


class XfluxError(Exception):
    def __init__(self, message, kind="error", status=None):
        super().__init__(message)
        self.kind = kind          # cap | no_key | http | network | parse
        self.status = status


def _scrub(text, key):
    text = str(text or "")
    if key:
        text = text.replace(key, "[key]")
    return re.sub(r"(?i)bearer\s+\S+", "Bearer [key]", text)


def looks_like_tweet(d):
    return isinstance(d, dict) and isinstance(d.get("text") or d.get("full_text"), str) and (d.get("id") or d.get("id_str") or d.get("tweet_id"))


def extract_tweets(obj, out=None):
    """Every tweet-like object anywhere in a JSON response: {id, text, created_at, likes, url}."""
    out = [] if out is None else out
    if isinstance(obj, dict):
        if looks_like_tweet(obj):
            tid = str(obj.get("id") or obj.get("id_str") or obj.get("tweet_id"))
            user = obj.get("user") or obj.get("author") or {}
            handle = (user.get("username") or user.get("screen_name")) if isinstance(user, dict) else None
            out.append({"id": tid, "text": (obj.get("text") or obj.get("full_text") or "").strip(),
                        "created_at": obj.get("created_at") or obj.get("createdAt") or "",
                        "likes": obj.get("like_count") or obj.get("favorite_count") or obj.get("likes") or 0,
                        "url": obj.get("url") or ("https://twitter.com/%s/status/%s" % (handle, tid) if handle else "")})
        else:
            for v in obj.values():
                extract_tweets(v, out)
    elif isinstance(obj, list):
        for v in obj:
            extract_tweets(v, out)
    return out


def next_cursor(obj):
    if isinstance(obj, dict):
        for k in ("next_cursor", "nextCursor", "cursor", "next"):
            v = obj.get(k)
            if isinstance(v, str) and v:
                return v
        for k in ("pagination", "meta", "paging"):
            c = next_cursor(obj.get(k))
            if c:
                return c
    return None


class Xflux:
    def __init__(self, store, key=None, day=None, opener=None, sleep=None):
        self.store = store
        self.key = (key if key is not None else os.environ.get("XFLUX_API_KEY") or "").strip()
        self.day = day
        self._open = opener or urllib.request.urlopen
        self.calls_this_run = 0

    def used_today(self):
        return self.store.used(self.day, CAP_NAME)

    def remaining(self):
        return max(0, DAILY_CAP - self.used_today())

    def _get(self, path, params=None):
        if not self.key:
            raise XfluxError("XFLUX_API_KEY is not set", "no_key")
        ok, n = self.store.take(self.day, CAP_NAME, DAILY_CAP)      # counted BEFORE the call, in one transaction
        if not ok:
            raise XfluxError("xflux daily cap reached (%d of %d calls used today)" % (n, DAILY_CAP), "cap")
        self.calls_this_run += 1
        url = BASE + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.key, "Accept": "application/json", "User-Agent": UA}, method="GET")
        try:
            with self._open(req, timeout=TIMEOUT) as resp:
                raw = resp.read(4 * 1024 * 1024)
        except urllib.error.HTTPError as err:
            body = _scrub(err.read(300).decode("utf-8", "replace"), self.key)
            raise XfluxError("xflux answered HTTP %s for %s: %s" % (err.code, path, body[:160]), "http", err.code)
        except (urllib.error.URLError, OSError) as err:
            raise XfluxError("xflux is not reachable: %s" % _scrub(getattr(err, "reason", err), self.key), "network")
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise XfluxError("xflux answered something that is not JSON for %s" % path, "parse")

    def user(self, username):
        return self._get(os.environ.get("XFLUX_PATH_USER", "/users/{username}").format(username=urllib.parse.quote(username)))

    def timeline(self, username, cursor=None):
        params = {"cursor": cursor} if cursor else None
        data = self._get(os.environ.get("XFLUX_PATH_TIMELINE", "/users/{username}/tweets").format(username=urllib.parse.quote(username)), params)
        return extract_tweets(data), next_cursor(data), data

    def search(self, query, cursor=None):
        params = {"q": query}
        if cursor:
            params["cursor"] = cursor
        data = self._get(os.environ.get("XFLUX_PATH_SEARCH", "/tweets/search"), params)
        return extract_tweets(data), next_cursor(data), data

    def tweet(self, tweet_id):
        return self._get(os.environ.get("XFLUX_PATH_TWEET", "/tweets/{id}").format(id=urllib.parse.quote(str(tweet_id))))
