"""Auto-posting APPROVED X items with the owner's own X developer app (OAuth 1.0a, user context). Standard library only.
OFF unless X_POSTING is on AND the four keys are set: X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET.
What it posts: approved X items that are waiting in "Ready to post" (posts, news posts, threads). NOT the wiki-article share posts (their link only exists after the
owner publishes the article: those stay in Ready to post for her). A thread is posted as replies to its own first tweet.
When: only in the daytime window (09:00 to 19:00 South African time), at least 2 hours apart, at most 3 a day, the oldest approved first.
After a post: the item is marked posted, the ledger gets the tweet link, Telegram says "Posted: <topic>". When X refuses: ONE retry (at least 10 minutes later), then a plain
message and the item stays in Ready to post (it is never tried again by itself). A thread that stopped half way continues from where it stopped: never a double post.
Never prints a key."""
import base64
import datetime
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from . import calendar, rules

API = "https://api.x.com/2/tweets"
VARS = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")
WINDOW = ((9, 0), (19, 0))          # South African time
MIN_GAP_MINUTES = 120
MAX_PER_DAY = 3
RETRY_MINUTES = 10
TIMEOUT = 25
KINDS = ("post", "news", "thread")


class XError(Exception):
    def __init__(self, message, status=None, kind="error"):
        super().__init__(message)
        self.status, self.kind = status, kind


def enabled(env=None):
    env = os.environ if env is None else env
    return (env.get("X_POSTING") or "").strip().lower() in ("on", "1", "true", "yes")


def missing(env=None):
    env = os.environ if env is None else env
    return [v for v in VARS if not (env.get(v) or "").strip()]


def _pct(s):
    return urllib.parse.quote(str(s), safe="-._~")


def oauth_header(method, url, env, nonce=None, ts=None, extra=None):
    """The OAuth 1.0a Authorization header for a request whose body is JSON (the body is not part of the signature)."""
    p = {"oauth_consumer_key": env["X_API_KEY"].strip(), "oauth_nonce": nonce or secrets.token_hex(16), "oauth_signature_method": "HMAC-SHA1",
         "oauth_timestamp": str(int(ts or time.time())), "oauth_token": env["X_ACCESS_TOKEN"].strip(), "oauth_version": "1.0"}
    signed = dict(p, **(extra or {}))                                       # extra: form/query parameters (none for a JSON body; used by the test with X's documented example)
    base = "&".join([method.upper(), _pct(url), _pct("&".join("%s=%s" % (k, v) for k, v in sorted((_pct(k), _pct(v)) for k, v in signed.items())))])
    key = "%s&%s" % (_pct(env["X_API_SECRET"].strip()), _pct(env["X_ACCESS_TOKEN_SECRET"].strip()))
    p["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join('%s="%s"' % (_pct(k), _pct(v)) for k, v in sorted(p.items()))


def reason_words(err):
    """What X said, in plain words for the owner."""
    st = getattr(err, "status", None)
    if st == 402 or err.kind == "billing":
        return "X says there is no credit left on your X developer account"
    if st == 429:
        return "X says the posting limit was reached"
    if st in (401,):
        return "X did not accept the keys (check the four X keys in Railway)"
    if st == 403:
        return "X refused it (the app needs Read and Write permission, or the credit or plan does not allow posting)"
    return "X gave an error"


class Poster:
    def __init__(self, env=None, opener=None):
        self.env = os.environ if env is None else env
        self.opener = opener or urllib.request.urlopen

    def tweet(self, text, reply_to=None):
        """-> the new tweet's id. Raises XError."""
        body = {"text": text}
        if reply_to:
            body["reply"] = {"in_reply_to_tweet_id": str(reply_to)}
        req = urllib.request.Request(API, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": oauth_header("POST", API, self.env), "Content-Type": "application/json", "User-Agent": "pixin"})
        try:
            with self.opener(req, timeout=TIMEOUT) as resp:
                data = json.loads(resp.read(200000).decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as err:
            raw = err.read(400).decode("utf-8", "replace")
            kind = "billing" if err.code == 402 or "credits" in raw.lower() or "billing" in raw.lower() else "error"
            raise XError("HTTP %d %s" % (err.code, " ".join(raw.split())[:120]), err.code, kind)
        except (urllib.error.URLError, OSError, ValueError) as err:
            raise XError(type(err).__name__, None, "network")
        tid = ((data or {}).get("data") or {}).get("id")
        if not tid:
            raise XError("no tweet id in the answer", None, "error")
        return str(tid)


def link_for(tweet_id):
    return "https://x.com/i/status/%s" % tweet_id


def _state(store, item_id):
    try:
        return json.loads(store.get("xpost_%d" % item_id, "{}") or "{}")
    except ValueError:
        return {}


def _save(store, item_id, st):
    store.put("xpost_%d" % item_id, json.dumps(st))


def _limits():
    """(window, min gap minutes, max per day). The behaviour file when it is valid, otherwise the repo limits."""
    try:
        from . import behaviour
        got = behaviour.xpost_limits()
    except Exception:
        got = None
    if not got:
        return WINDOW, MIN_GAP_MINUTES, MAX_PER_DAY
    return got["window"], got["min_gap_minutes"], got["max_per_day"]


def _window_ok(now_sast, window=None):
    hm = (now_sast.hour, now_sast.minute)
    window = WINDOW if window is None else window
    return window[0] <= hm < window[1]


def due_item(store, now_utc, now_sast):
    """The next approved X item to post, or None. Respects the window, the gap, the daily cap and the one-retry rule."""
    window, gap, cap = _limits()
    if not _window_ok(now_sast, window):
        return None
    last = store.get("xpost_last")
    if last and now_utc - float(last) < gap * 60:
        return None
    day = calendar.day_str(now_sast)
    if int(store.get("xpost_count_" + day, "0") or 0) >= cap:
        return None
    for it in reversed(store.approved_posts(60)):                         # oldest approval first
        if it["platform"] != "X" or it["kind"] not in KINDS:
            continue
        st = _state(store, it["id"])
        if st.get("gave_up"):
            continue
        if st.get("retry_at") and now_utc < st["retry_at"]:
            continue
        return it
    return None


def post_one(store, it, poster, now_utc, say, log, today):
    """Posts (or continues) one item. -> 'posted' | 'retry' | 'failed'. Never raises."""
    tweets = rules.split_thread(it["text"])
    st = _state(store, it["id"])
    ids = list(st.get("ids") or [])
    try:
        for n in range(len(ids), len(tweets)):
            tid = poster.tweet(tweets[n], reply_to=ids[-1] if ids else None)
            ids.append(tid)
            st["ids"] = ids
            _save(store, it["id"], st)                                      # written at once: a restart never posts the same tweet twice
    except XError as err:
        st["tries"] = int(st.get("tries") or 0) + 1
        why = reason_words(err)
        log("x post: item %d failed (%s; try %d)" % (it["id"], str(err)[:140], st["tries"]))
        if st["tries"] >= 2:
            st["gave_up"] = True
            _save(store, it["id"], st)
            part = "" if not ids else " Part of the thread (%d of %d tweets) is already on X: finish it by hand." % (len(ids), len(tweets))
            say("I could not post \"%s\" to X. %s. It stays in Ready to post: post it yourself, then type posted all.%s" % (it["topic"], why, part))
            return "failed"
        st["retry_at"] = now_utc + RETRY_MINUTES * 60
        _save(store, it["id"], st)
        return "retry"
    st["done"] = True
    _save(store, it["id"], st)
    store.mark_posted([it["id"]], today, link=link_for(ids[0]))
    store.put("xpost_last", str(now_utc))
    day = today
    store.put("xpost_count_" + day, str(int(store.get("xpost_count_" + day, "0") or 0) + 1))
    log("x post: item %d posted (%d tweet(s))" % (it["id"], len(ids)))
    say("Posted: %s" % it["topic"])
    return "posted"


def tick(store, say, log, now_utc=None, now_sast=None, poster=None, env=None):
    """One look: post at most one item. Safe to call every minute. -> what happened ('' = nothing)."""
    env = os.environ if env is None else env
    if not enabled(env) or missing(env):
        return ""
    now_utc = time.time() if now_utc is None else now_utc
    now_sast = now_sast or calendar.now_sast(datetime.datetime.fromtimestamp(now_utc, datetime.timezone.utc))
    it = due_item(store, now_utc, now_sast)
    if not it:
        return ""
    return post_one(store, it, poster or Poster(env), now_utc, say, log, calendar.day_str(now_sast))
