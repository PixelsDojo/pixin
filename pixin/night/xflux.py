"""xflux: READ-ONLY access to X (third party). Base URL https://www.xfluxapi.com/api/v1, header `Authorization: Bearer <XFLUX_API_KEY>`.
A HARD cap of 25 calls a day (the plan is 1,000 a month), counted in the tracker BEFORE each call, whatever the call's result. Nothing here can
post, reply, like or follow: only GET requests exist in this client.

Paths, from xflux's docs (xfluxapi.com/docs/api): GET /users/<username> (the account), GET /users/<HANDLE>/tweets?limit=N (a timeline: it takes the HANDLE, never a numeric id),
GET /search?q=...&limit=N (a search: NOT /tweets/search, which xflux reads as a tweet id). The paths stay settings (XFLUX_PATH_TIMELINE, XFLUX_PATH_SEARCH, XFLUX_PATH_TWEET) in case
xflux changes them; a Railway variable with an old wrong path would override the defaults, so remove it. `PIXIN_RUN_ONCE=xflux_test` (Telegram: run xflux) calls the live API and shows what came back.
Any id kept anywhere is kept as a STRING: tweet and user ids are bigger than a float can hold.
The response parser does not assume one schema: it collects every object that looks like a tweet.
"""
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("XFLUX_BASE_URL", "https://www.xfluxapi.com/api/v1").rstrip("/")
DAILY_CAP = int(os.environ.get("XFLUX_DAILY_CAP", "25") or 25)
CAP_NAME = "xflux"
TIMEOUT = 25
UA = "node"
LIMIT = int(os.environ.get("XFLUX_LIMIT", "20") or 20)       # posts asked for per call (a call costs the same whatever the limit)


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


ID_KEYS = ("id", "id_str", "tweet_id", "tweetId", "rest_id", "restId", "status_id")
TEXT_KEYS = ("text", "full_text", "fullText", "tweet_text", "tweetText", "content", "body", "message", "note_tweet_text")
LIKE_KEYS = ("like_count", "likeCount", "favorite_count", "favoriteCount", "favourite_count", "likes", "favorites")
HANDLE_KEYS = ("username", "screen_name", "screenName", "handle", "user_name", "userName")


def _flat(d):
    """A tweet object with a wrapper ('legacy', 'tweet', 'core', 'public_metrics', 'metrics', 'stats') merged into one level."""
    out = dict(d)
    for k in ("legacy", "tweet", "core", "public_metrics", "publicMetrics", "metrics", "stats", "statistics"):
        v = d.get(k)
        if isinstance(v, dict):
            for kk, vv in v.items():
                out.setdefault(kk, vv)
    return out


def _first(d, keys, kind):
    for k in keys:
        v = d.get(k)
        if isinstance(v, kind) and v != "":
            return v
    return None


def looks_like_tweet(d):
    if not isinstance(d, dict):
        return False
    f = _flat(d)
    return _first(f, TEXT_KEYS, str) is not None and (_first(f, ID_KEYS, (str, int)) is not None)


def _users_by_id(obj, out=None):
    """{author id: handle} from any list of user objects in the response (X-style 'includes': {'users': [...]})."""
    out = {} if out is None else out
    if isinstance(obj, dict):
        h, i = _first(obj, HANDLE_KEYS, str), _first(obj, ("id", "id_str", "rest_id", "user_id"), (str, int))
        if h and i is not None and not looks_like_tweet(obj):
            out[str(i)] = h
        for v in obj.values():
            _users_by_id(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _users_by_id(v, out)
    return out


def extract_tweets(obj, out=None, users=None):
    """Every tweet-like object anywhere in a JSON response: {id, text, created_at, likes, url}. Accepts the common shapes: X-API-v2 style
    ({data: [{id, text, author_id, public_metrics}], includes: {users}}), legacy/rest_id style, and plain {id, content|text|full_text}."""
    top = out is None
    out = [] if out is None else out
    if top:
        users = _users_by_id(obj)
    if isinstance(obj, dict):
        if looks_like_tweet(obj):
            f = _flat(obj)
            tid = str(_first(f, ID_KEYS, (str, int)))
            user = obj.get("user") or obj.get("author") or obj.get("core") or {}
            if isinstance(user, dict) and isinstance(user.get("user_results"), dict):
                user = (user["user_results"].get("result") or {})
            handle = _first(user, HANDLE_KEYS, str) if isinstance(user, dict) else None
            if not handle and isinstance(user, dict) and isinstance(user.get("legacy"), dict):
                handle = _first(user["legacy"], HANDLE_KEYS, str)
            if not handle:
                aid = f.get("author_id") or f.get("authorId") or f.get("user_id")
                handle = (users or {}).get(str(aid)) if aid is not None else None
            if not handle and isinstance(f.get("author"), str) and re.fullmatch(r"[A-Za-z0-9_]{1,15}", f["author"]):
                handle = f["author"]
            likes = _first(f, LIKE_KEYS, (int, float, str)) or 0
            try:
                likes = int(likes)
            except (TypeError, ValueError):
                likes = 0
            url = obj.get("url") if isinstance(obj.get("url"), str) and obj.get("url").startswith("http") else ""
            out.append({"id": tid, "text": html.unescape(_first(f, TEXT_KEYS, str)).strip(),
                        "created_at": str(f.get("created_at") or f.get("createdAt") or f.get("date") or ""), "likes": likes,
                        "handle": (handle or "").lstrip("@"),
                        "url": re.sub(r"https?://(?:www\.)?x\.com/", "https://twitter.com/", url) or (("https://twitter.com/%s/status/%s" % (handle, tid)) if handle else "")})
        else:
            for v in obj.values():
                extract_tweets(v, out, users)
    elif isinstance(obj, list):
        for v in obj:
            extract_tweets(v, out, users)
    return out


def next_cursor(obj):
    if isinstance(obj, dict):
        for k in ("next_cursor", "nextCursor", "next_token", "nextToken", "end_cursor", "endCursor", "cursor", "next_page_token", "next"):
            v = obj.get(k)
            if isinstance(v, str) and v:
                return v
        for k in ("pagination", "meta", "paging", "page_info", "pageInfo"):
            c = next_cursor(obj.get(k))
            if c:
                return c
    return None


def _tname(v):
    if isinstance(v, list):
        return "list[%d]" % len(v)
    if isinstance(v, dict):
        return "dict"
    return type(v).__name__


def _items(obj, depth=0):
    """The first list of objects anywhere in the response (the likely tweets)."""
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        return obj
    if isinstance(obj, dict) and depth < 4:
        for v in obj.values():
            r = _items(v, depth + 1)
            if r:
                return r
    return None


def describe(obj, limit=300):
    """The SHAPE of a response in words, no values: top-level keys with types, the type of 'data', the keys of its first item (with types and, for
    nested objects, their keys). For the xflux_test job: shows what came back when the parser recognised nothing. At most `limit` characters."""
    if not isinstance(obj, (dict, list)):
        return type(obj).__name__
    parts = []
    if isinstance(obj, dict):
        parts.append("top-level: " + ", ".join("%s(%s)" % (k, _tname(v)) for k, v in list(obj.items())[:8]))
        data = obj.get("data")
        if data is not None:
            parts.append("data is %s" % _tname(data) + ((" with keys " + ", ".join(list(data.keys())[:10])) if isinstance(data, dict) else ""))
        for k in ("meta", "pagination", "paging"):
            if isinstance(obj.get(k), dict):
                parts.append("%s keys: %s" % (k, ", ".join(list(obj[k].keys())[:8])))
    else:
        parts.append("top-level: list[%d]" % len(obj))
    first = (_items(obj) or [None])[0]
    if isinstance(first, dict):
        bits = []
        for k, v in list(first.items())[:14]:
            bits.append("%s(%s)" % (k, _tname(v)) if not isinstance(v, dict) else "%s{%s}" % (k, ",".join(list(v.keys())[:6])))
        parts.append("first item: " + ", ".join(bits))
    else:
        parts.append("no list of objects found")
    return ("; ".join(parts))[:limit]


TIMELINE_GAP = 8.0          # seconds between timeline calls: polite, so a night of creators does not trip the limit
RETRY_CAP = 45              # a Retry-After wait is never longer than this
RATE_TRIES = 3              # a 429 is waited out this many times before the caller skips that creator


def _retry_after(err, body):
    raw = None
    try:
        raw = err.headers.get("Retry-After") if getattr(err, "headers", None) else None
    except Exception:
        raw = None
    if raw is None:
        m = re.search(r"retry[-_ ]after[\"']?\s*[:=]\s*\"?(\d+(?:\.\d+)?)", body or "", re.I)
        raw = m.group(1) if m else None
    try:
        return min(RETRY_CAP, max(0.0, float(raw)))
    except (TypeError, ValueError):
        return 2.0


class Xflux:
    def __init__(self, store, key=None, day=None, opener=None, sleep=None):
        self.store = store
        self.key = (key if key is not None else os.environ.get("XFLUX_API_KEY") or "").strip()
        self.day = day
        self._open = opener or urllib.request.urlopen
        self.sleep = sleep if sleep is not None else time.sleep
        self.calls_this_run = 0
        self._timeline_done = False

    def used_today(self):
        return self.store.used(self.day, CAP_NAME)

    def remaining(self):
        return max(0, DAILY_CAP - self.used_today())

    def _refund(self):
        """A refused rate-limit call is not counted against the daily cap."""
        self.calls_this_run = max(0, self.calls_this_run - 1)
        if hasattr(self.store, "give_back"):
            self.store.give_back(self.day, CAP_NAME)

    def _once(self, path, params):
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
            body = err.read(300).decode("utf-8", "replace")
            if err.code == 429:
                self._refund()
                self._last_retry = _retry_after(err, body)
                raise XfluxError("xflux answered HTTP 429 for %s: %s" % (path, _scrub(body, self.key)[:160]), "rate_limit", 429)
            raise XfluxError("xflux answered HTTP %s for %s: %s" % (err.code, path, _scrub(body, self.key)[:160]), "http", err.code)
        except (urllib.error.URLError, OSError) as err:
            raise XfluxError("xflux is not reachable: %s" % _scrub(getattr(err, "reason", err), self.key), "network")
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise XfluxError("xflux answered something that is not JSON for %s" % path, "parse")

    def _get(self, path, params=None):
        """One GET. On HTTP 429: do not count it, wait for Retry-After, and try again up to RATE_TRIES. Then raise rate_limit."""
        last = None
        for attempt in range(RATE_TRIES):
            try:
                return self._once(path, params)
            except XfluxError as err:
                if err.kind != "rate_limit":
                    raise
                last = err
                if attempt + 1 >= RATE_TRIES:
                    break
                self.sleep(self._last_retry if getattr(self, "_last_retry", None) is not None else 2)
        raise XfluxError("xflux rate limit after %d tries for %s" % (RATE_TRIES, path), "rate_limit", 429) from last

    def user(self, username):
        return self._get(os.environ.get("XFLUX_PATH_USER", "/users/{username}").format(username=urllib.parse.quote(username)))

    def timeline(self, username, cursor=None, limit=LIMIT):
        """A timeline BY HANDLE (no @): GET /users/<handle>/tweets?limit=N. Calls are spaced 2.5 s apart."""
        if self._timeline_done:
            self.sleep(TIMELINE_GAP)
        self._timeline_done = True
        params = {"limit": int(limit)}
        if cursor:
            params["cursor"] = cursor
        data = self._get(os.environ.get("XFLUX_PATH_TIMELINE", "/users/{username}/tweets").format(username=urllib.parse.quote(str(username).lstrip("@"))), params)
        return extract_tweets(data), next_cursor(data), data

    def search(self, query, cursor=None, limit=LIMIT):
        """GET /search?q=...&limit=N"""
        params = {"q": query, "limit": int(limit)}
        if cursor:
            params["cursor"] = cursor
        data = self._get(os.environ.get("XFLUX_PATH_SEARCH", "/search"), params)
        return extract_tweets(data), next_cursor(data), data

    def tweet(self, tweet_id):
        return self._get(os.environ.get("XFLUX_PATH_TWEET", "/tweets/{id}").format(id=urllib.parse.quote(str(tweet_id))))
