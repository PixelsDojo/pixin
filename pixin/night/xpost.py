"""Auto-posting APPROVED X items with the owner's own X developer app. Standard library only.
OAuth 2.0 user context (new apps): X_CLIENT_ID, X_REFRESH_TOKEN, optional X_CLIENT_SECRET and X_ACCESS_TOKEN.
OAuth 1.0a user context (older apps): X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET.
OFF unless X_POSTING is on AND one of those two sets is complete. OAuth 2.0 is used when its required variables are set.
What it posts: approved X items that are waiting in "Ready to post" (posts, news posts, threads). NOT the wiki-article share posts (their link only exists after the
owner publishes the article: those stay in Ready to post for her). A thread is posted as replies to its own first tweet.
When: only in the daytime window (09:00 to 19:00 South African time), at least 2 hours apart, at most 3 a day, the oldest still-recent approved item first. Approvals older than the Ready to post stale window (PIXIN_READY_STALE_DAYS, default 7) stay in Not posted and are never auto-posted.
After a post: the item is marked posted, the ledger gets the tweet link, Telegram says "Posted: <topic>". When X refuses: ONE retry (at least 10 minutes later), then a plain
message and the item stays in Ready to post (it is never tried again by itself). A thread that stopped half way continues from where it stopped: never a double post.
Never prints a key, token, secret or Authorization header."""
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

from . import calendar, ready, rules

API = "https://api.x.com/2/tweets"
ME_URL = "https://api.x.com/2/users/me"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
USER_STORE = "xpost_user_id"
VARS = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")          # OAuth 1.0a (older apps)
OAUTH2_REQUIRED = ("X_CLIENT_ID", "X_REFRESH_TOKEN")
OAUTH2_VARS = ("X_CLIENT_ID", "X_CLIENT_SECRET", "X_REFRESH_TOKEN", "X_ACCESS_TOKEN")
SECRET_VARS = ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET",
               "X_CLIENT_ID", "X_CLIENT_SECRET", "X_REFRESH_TOKEN")
STORE_KEY = "xpost_oauth2"
WINDOW = ((9, 0), (19, 0))          # South African time
MIN_GAP_MINUTES = 120
MAX_PER_DAY = 3
RETRY_MINUTES = 10
TIMEOUT = 25
SKEW = 60                           # refresh this many seconds before the access token expires
KINDS = ("post", "news", "thread")


class XError(Exception):
    def __init__(self, message, status=None, kind="error"):
        super().__init__(message)
        self.status, self.kind = status, kind


def enabled(env=None):
    env = os.environ if env is None else env
    return (env.get("X_POSTING") or "").strip().lower() in ("on", "1", "true", "yes")


def _val(env, name):
    return (env.get(name) or "").strip()


def oauth2_ready(env=None):
    env = os.environ if env is None else env
    return all(_val(env, v) for v in OAUTH2_REQUIRED)


def oauth1_ready(env=None):
    env = os.environ if env is None else env
    return all(_val(env, v) for v in VARS)


def auth_mode(env=None):
    """'oauth2' when the OAuth 2.0 variables are set, else 'oauth1' when the four older keys are set, else None."""
    env = os.environ if env is None else env
    if oauth2_ready(env):
        return "oauth2"
    if oauth1_ready(env):
        return "oauth1"
    return None


def missing(env=None):
    env = os.environ if env is None else env
    if auth_mode(env):
        return []
    oauth2_hint = any(_val(env, v) for v in ("X_CLIENT_ID", "X_CLIENT_SECRET", "X_REFRESH_TOKEN"))
    oauth1_hint = any(_val(env, v) for v in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN_SECRET"))
    if oauth2_hint or not oauth1_hint:
        return [v for v in OAUTH2_REQUIRED if not _val(env, v)]
    return [v for v in VARS if not _val(env, v)]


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


def _fingerprint(value):
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def scrub(text, env=None, extra=()):
    """Replace known secrets in a string. Never used to print a secret: only to keep one out of an error or a log."""
    out = str(text or "")
    env = os.environ if env is None else env
    vals = [_val(env, k) for k in SECRET_VARS]
    vals.extend(str(x) for x in extra if x)
    for v in sorted({v for v in vals if v and len(v) >= 4}, key=len, reverse=True):
        out = out.replace(v, "[secret]")
    return out


def reason_words(err, env=None):
    """What X said, in plain words for the owner."""
    st = getattr(err, "status", None)
    if st == 402 or err.kind == "billing":
        return "X says there is no credit left on your X developer account"
    if st == 429:
        return "X says the posting limit was reached"
    if st in (401,):
        mode = auth_mode(env) if env is not None else None
        if mode == "oauth2" or (env is None and getattr(err, "kind", "") == "oauth2"):
            return "X did not accept the login (check X_CLIENT_ID, X_REFRESH_TOKEN and X_ACCESS_TOKEN in Railway; if you made a new refresh token, paste the new one)"
        if mode == "oauth1":
            return "X did not accept the keys (check the four X keys in Railway)"
        return "X did not accept the login (check the X posting variables in Railway)"
    if st == 403:
        return "X refused it (the app needs Read and Write permission, or the credit or plan does not allow posting)"
    return "X gave an error"


class Poster:
    def __init__(self, env=None, opener=None, store=None, now=None):
        self.env = os.environ if env is None else env
        self.opener = opener or urllib.request.urlopen
        self.store = store
        self.now = now or time.time
        self.mode = auth_mode(self.env)
        self._tok = None                                                    # in-memory OAuth 2.0 tokens for this Poster

    def tweet(self, text, reply_to=None):
        """-> the new tweet's id. Raises XError."""
        if self.mode == "oauth2":
            return self._tweet_oauth2(text, reply_to)
        return self._tweet_oauth1(text, reply_to)

    def user_id(self):
        """The authenticated account's numeric id (string). Cached in the tracker. Raises XError."""
        if self.store is not None:
            cached = (self.store.get(USER_STORE) or "").strip()
            if cached.isdigit():
                return cached
        data = self._authorized("GET", ME_URL)
        uid = str(((data or {}).get("data") or {}).get("id") or "")
        if not uid:
            raise XError("no user id in the answer", None, "error")
        if self.store is not None:
            self.store.put(USER_STORE, uid)
        return uid

    def repost(self, tweet_id):
        """Retweet one post as the authenticated account. -> True. Raises XError."""
        tid = str(tweet_id or "").strip()
        if not tid:
            raise XError("no tweet id", None, "error")
        uid = self.user_id()
        url = "https://api.x.com/2/users/%s/retweets" % uid
        data = self._authorized("POST", url, {"tweet_id": tid})
        if not ((data or {}).get("data") or {}).get("retweeted") and not ((data or {}).get("data") or {}).get("id"):
            # X answers {"data": {"retweeted": true}}; accept a bare ok as well
            if not (data or {}).get("data"):
                raise XError("no retweet confirmation in the answer", None, "error")
        return True

    def _authorized(self, method, url, body=None):
        """One X API call with the current login. OAuth 2.0 refreshes once on 401. -> parsed JSON."""
        if self.mode == "oauth2":
            token = self._access_token()
            try:
                return self._send(method, url, body, "Bearer " + token)
            except XError as err:
                if err.status != 401:
                    raise
                token = self._refresh()
                return self._send(method, url, body, "Bearer " + token)
        header = oauth_header(method, url, self.env)
        return self._send(method, url, body, header)

    def _tweet_oauth1(self, text, reply_to=None):
        return self._send_tweet(text, reply_to, oauth_header("POST", API, self.env))

    def _tweet_oauth2(self, text, reply_to=None):
        token = self._access_token()
        try:
            return self._send_tweet(text, reply_to, "Bearer " + token)
        except XError as err:
            if err.status != 401:
                raise
            token = self._refresh()                                         # one refresh, then retry this tweet once
            return self._send_tweet(text, reply_to, "Bearer " + token)

    def _send_tweet(self, text, reply_to, authorization):
        body = {"text": text}
        if reply_to:
            body["reply"] = {"in_reply_to_tweet_id": str(reply_to)}
        data = self._send("POST", API, body, authorization)
        tid = ((data or {}).get("data") or {}).get("id")
        if not tid:
            raise XError("no tweet id in the answer", None, "error")
        return str(tid)

    def _send(self, method, url, body, authorization):
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": authorization, "User-Agent": "pixin"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=payload, method=method, headers=headers)
        try:
            with self.opener(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read(200000).decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as err:
            raw = err.read(400).decode("utf-8", "replace")
            kind = "billing" if err.code == 402 or "credits" in raw.lower() or "billing" in raw.lower() else "error"
            raise XError(self._safe("HTTP %d %s" % (err.code, " ".join(raw.split())[:120])), err.code, kind)
        except (urllib.error.URLError, OSError, ValueError) as err:
            raise XError(self._safe(type(err).__name__), None, "network")

    def _safe(self, text):
        extra = []
        if self._tok:
            extra.extend([self._tok.get("access_token"), self._tok.get("refresh_token")])
        return scrub(text, self.env, extra)

    def _load_tokens(self):
        """The OAuth 2.0 tokens to use: rotated values from the store, unless the owner pasted a new X_REFRESH_TOKEN."""
        seed = _val(self.env, "X_REFRESH_TOKEN")
        seed_fp = _fingerprint(seed)
        st = {}
        if self.store is not None:
            try:
                st = json.loads(self.store.get(STORE_KEY, "") or "{}") or {}
            except ValueError:
                st = {}
        if not isinstance(st, dict):
            st = {}
        if st.get("seed_fp") == seed_fp and st.get("refresh_token"):
            self._tok = {"seed_fp": seed_fp, "refresh_token": st.get("refresh_token"),
                         "access_token": st.get("access_token") or "", "expires_at": float(st.get("expires_at") or 0)}
            return self._tok
        self._tok = {"seed_fp": seed_fp, "refresh_token": seed, "access_token": _val(self.env, "X_ACCESS_TOKEN"), "expires_at": 0.0}
        return self._tok

    def _save_tokens(self):
        if self.store is None or not self._tok:
            return
        self.store.put(STORE_KEY, json.dumps({"seed_fp": self._tok["seed_fp"], "refresh_token": self._tok["refresh_token"],
                                              "access_token": self._tok.get("access_token") or "", "expires_at": self._tok.get("expires_at") or 0}))

    def _access_ok(self, tok):
        access = (tok or {}).get("access_token") or ""
        if not access:
            return False
        exp = float((tok or {}).get("expires_at") or 0)
        if exp and self.now() >= exp - SKEW:
            return False
        return True                                                         # no expiry known: try the token; a 401 refreshes

    def _access_token(self):
        tok = self._tok or self._load_tokens()
        if self._access_ok(tok):
            return tok["access_token"]
        return self._refresh()

    def _refresh(self):
        tok = self._tok or self._load_tokens()
        client_id = _val(self.env, "X_CLIENT_ID")
        secret = _val(self.env, "X_CLIENT_SECRET")
        fields = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]}
        headers = {"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "pixin"}
        if secret:
            headers["Authorization"] = "Basic " + base64.b64encode(("%s:%s" % (client_id, secret)).encode("utf-8")).decode("ascii")
        else:
            fields["client_id"] = client_id                                 # public PKCE client: client_id in the form body
        req = urllib.request.Request(TOKEN_URL, data=urllib.parse.urlencode(fields).encode(), method="POST", headers=headers)
        try:
            with self.opener(req, timeout=TIMEOUT) as resp:
                data = json.loads(resp.read(200000).decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as err:
            raw = err.read(400).decode("utf-8", "replace")
            raise XError(self._safe("HTTP %d %s" % (err.code, " ".join(raw.split())[:120])), err.code, "oauth2")
        except (urllib.error.URLError, OSError, ValueError) as err:
            raise XError(self._safe(type(err).__name__), None, "network")
        access = (data or {}).get("access_token")
        if not access:
            raise XError("no access token in the refresh answer", None, "oauth2")
        new_refresh = (data or {}).get("refresh_token") or tok["refresh_token"]
        expires_in = int((data or {}).get("expires_in") or 7200)
        self._tok = {"seed_fp": tok["seed_fp"], "refresh_token": new_refresh, "access_token": access,
                     "expires_at": self.now() + max(60, expires_in)}
        self._save_tokens()
        return access


def link_for(tweet_id):
    return "https://x.com/i/status/%s" % tweet_id


def repost_tweet(tweet_id, env=None, store=None, opener=None, poster=None):
    """Retweet tweet_id with the owner's X login (OAuth 2.0 refresh, or the older OAuth 1.0a keys). Standard library only.
    -> True. Raises XError. Never prints a token."""
    p = poster or Poster(env, opener=opener, store=store)
    return p.repost(tweet_id)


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
    now = datetime.datetime.fromtimestamp(now_utc, datetime.timezone.utc).replace(tzinfo=None)
    recent, _stale = ready.split_by_age(store.approved_posts(60), now=now)  # same 7-day window as Ready to post / posted all
    for it in reversed(recent):                                           # oldest approval first, never the Not posted backlog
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
    tweets = rules.split_thread(rules.prepare_x_text(it["text"]))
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
        env = getattr(poster, "env", None)
        tok = getattr(poster, "_tok", None) or {}
        why = reason_words(err, env)
        log("x post: item %d failed (%s; try %d)" % (it["id"], scrub(str(err), env, [tok.get("access_token"), tok.get("refresh_token")])[:140], st["tries"]))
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
    return post_one(store, it, poster or Poster(env, store=store), now_utc, say, log, calendar.day_str(now_sast))
