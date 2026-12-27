"""Repost the owner's own X posts when she tags Pixin. Standard library only.

Only PIXIN_OWNER_X_HANDLE (default lizzylizzysims) can trigger this. Other accounts are ignored.
One xflux timeline read per scan. Already-seen post ids are never offered twice.
publish_mode from the site: auto (and X_POSTING on) reposts at once; approval asks with 1-tap buttons; off notifies only.
"""
import datetime
import json
import os
import re

from . import site_publish, xpost

OWNER_DEFAULT = "lizzylizzysims"
PIXIN_DEFAULT = "pixelsdojo"
SEEN = "owner-repost"
PENDING = "owner_repost_"
RECENT_HOURS = 48


def owner_handle(env=None):
    env = os.environ if env is None else env
    return (env.get("PIXIN_OWNER_X_HANDLE") or OWNER_DEFAULT).strip().lstrip("@") or OWNER_DEFAULT


def pixin_handle(env=None):
    env = os.environ if env is None else env
    return (env.get("PIXIN_X_HANDLE") or PIXIN_DEFAULT).strip().lstrip("@") or PIXIN_DEFAULT


def tags_handle(text, handle):
    h = (handle or "").lstrip("@")
    if not h:
        return False
    return bool(re.search(r"(?i)(?<![A-Za-z0-9_])@%s\b" % re.escape(h), text or ""))


def is_retweet(text):
    return (text or "").lstrip().startswith("RT @")


def is_reply(text):
    return (text or "").lstrip().startswith("@")


def eligible(tweet, owner=None, pixin=None):
    """True when this is the owner's own post (or her reply) that tags Pixin. Retweets never count."""
    text = (tweet or {}).get("text") or ""
    if is_retweet(text):
        return False
    handle = str((tweet or {}).get("handle") or (tweet or {}).get("username") or "").lstrip("@")
    owner = owner or owner_handle()
    if handle and handle.lower() != owner.lower():
        return False
    return tags_handle(text, pixin or pixin_handle())


def post_url(tweet, owner=None):
    url = (tweet or {}).get("url") or ""
    if url.startswith("http"):
        return url
    tid = str((tweet or {}).get("id") or "")
    who = owner or owner_handle()
    return "https://x.com/%s/status/%s" % (who, tid) if tid else ""


def _recent(tweet, now=None, hours=RECENT_HOURS):
    raw = (tweet or {}).get("created_at") or ""
    if not raw:
        return True
    try:
        when = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        try:
            when = datetime.datetime.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            return True
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    return (now - when).total_seconds() <= hours * 3600


def remember(store, tweet):
    tid = str(tweet.get("id") or "")
    info = {"id": tid, "url": post_url(tweet), "text": (tweet.get("text") or "")[:400], "status": "pending"}
    store.put(PENDING + tid, json.dumps(info))
    return info


def recalled(store, tweet_id):
    raw = store.get(PENDING + str(tweet_id))
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def keyboard(tweet_id):
    tid = str(tweet_id)
    return {"inline_keyboard": [[
        {"text": "Repost now", "callback_data": "rt:%s" % tid},
        {"text": "Skip", "callback_data": "rk:%s" % tid},
    ]]}


def find_tagged(tweets, store, owner=None, pixin=None, now=None):
    """New owner posts that tag Pixin. Marks every scanned id as seen so a later scan never offers it again."""
    owner = owner or owner_handle()
    pixin = pixin or pixin_handle()
    found = []
    for t in tweets or []:
        tid = str(t.get("id") or "")
        if not tid:
            continue
        already = store.seen(SEEN, tid)
        store.mark_seen(SEEN, tid)
        if already:
            continue
        if not eligible(t, owner, pixin):
            continue
        if not _recent(t, now):
            continue
        found.append(t)
    return found


def scan(store, xf, door=None, bot=None, log=None, now=None, env=None, poster=None):
    """One owner-timeline read (1 xflux call). -> number of posts handled. Never raises."""
    log = log or (lambda m: None)
    env = os.environ if env is None else env
    if not xf or not getattr(xf, "key", None):
        return 0
    if xf.remaining() < 1:
        log("owner scan: no xflux calls left today")
        return 0
    handle = owner_handle(env)
    try:
        tweets, _, _ = xf.timeline(handle)
    except Exception as err:
        log("owner scan: could not read @%s (%s)" % (handle, str(err)[:120]))
        return 0
    tagged = find_tagged(tweets, store, owner=handle, pixin=pixin_handle(env), now=now)
    n = 0
    for t in tagged:
        handle_one(store, t, door=door, bot=bot, log=log, env=env, poster=poster)
        n += 1
    if tagged:
        log("owner scan: %d new post(s) from @%s tagged @%s" % (n, handle, pixin_handle(env)))
    return n


def handle_one(store, tweet, door=None, bot=None, log=None, env=None, poster=None):
    log = log or (lambda m: None)
    env = os.environ if env is None else env
    info = remember(store, tweet)
    url = info["url"]
    mode = site_publish.mode_of(door)
    posting = xpost.enabled(env) and not xpost.missing(env)
    if mode == "auto" and posting:
        return _do_repost(store, info, bot=bot, log=log, env=env, poster=poster, auto=True)
    if mode == "off" or not posting:
        text = "You tagged @%s on X:\n%s" % (pixin_handle(env), url)
        if mode == "off":
            text += "\nReposting is off, so I did not repost it."
        elif not posting:
            text += "\nX posting is off, so I did not repost it."
        _say(bot, text)
        info["status"] = "notified"
        store.put(PENDING + info["id"], json.dumps(info))
        return "notified"
    text = "You tagged @%s on X:\n%s\nTap Repost now to retweet it from @%s, or Skip." % (
        pixin_handle(env), url, pixin_handle(env))
    _say(bot, text, reply_markup=keyboard(info["id"]))
    return "asked"


def tap_repost(store, tweet_id, bot=None, log=None, env=None, poster=None):
    info = recalled(store, tweet_id) or {"id": str(tweet_id), "url": xpost.link_for(tweet_id), "status": "pending"}
    if info.get("status") == "reposted":
        return "Already reposted: %s" % (info.get("url") or xpost.link_for(tweet_id))
    if info.get("status") == "skipped":
        return "That post was skipped."
    return _do_repost(store, info, bot=None, log=log, env=env, poster=poster, auto=False)


def tap_skip(store, tweet_id):
    info = recalled(store, tweet_id) or {"id": str(tweet_id), "status": "pending"}
    if info.get("status") == "reposted":
        return "Already reposted: %s" % (info.get("url") or "")
    info["status"] = "skipped"
    store.put(PENDING + str(tweet_id), json.dumps(info))
    return "Skipped. I will not repost that post."


def _do_repost(store, info, bot=None, log=None, env=None, poster=None, auto=False):
    log = log or (lambda m: None)
    env = os.environ if env is None else env
    url = info.get("url") or xpost.link_for(info.get("id"))
    if not xpost.enabled(env) or xpost.missing(env):
        msg = "X posting is off, so I could not repost %s" % url
        _say(bot, msg)
        return msg
    try:
        xpost.repost_tweet(info["id"], env=env, store=store, poster=poster)
    except Exception as err:
        why = xpost.reason_words(err, env) if isinstance(err, xpost.XError) else "X gave an error"
        log("owner repost failed: %s" % str(err)[:120])
        msg = "I could not repost %s. %s." % (url, why)
        _say(bot, msg)
        return msg
    info["status"] = "reposted"
    store.put(PENDING + str(info["id"]), json.dumps(info))
    msg = "Reposted: %s" % url
    _say(bot, msg)
    return msg


def _say(bot, text, reply_markup=None):
    if not bot:
        return
    try:
        bot.send(text, reply_markup=reply_markup)
    except Exception:
        pass
