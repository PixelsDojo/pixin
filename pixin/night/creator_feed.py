"""Reading X through xflux WITHOUT its tweet search (which fails with HTTP 502 on xflux's side): the timelines of the creators the owner listed in the site's
Pixin tab, and of the official account. A timeline is read BY THE ACCOUNT'S NUMERIC ID (the lookup is made once and remembered: 1 call, then 1 call per read).
The day's 25 calls are shared: the official account first, then the creators in turn (a few each night, round robin), and a reserve is always left.
Search stays only as a fallback, and is not tried again for 3 days after it failed."""
import datetime
import os

from . import voice

OFFICIAL = os.environ.get("PIXIN_OFFICIAL_HANDLE", "pixels_online")
RESERVE = int(os.environ.get("PIXIN_XFLUX_RESERVE", "4") or 4)                 # calls of the daily cap that are never spent on reading creators
MAX_CREATOR_CALLS = int(os.environ.get("PIXIN_CREATOR_CALLS", "8") or 8)        # per night, user lookups included
SEARCH_RETRY_DAYS = 3


def uid_for(xf, store, handle):
    """The numeric id of a handle: remembered, else ONE user lookup. -> (id or '', calls used)"""
    key = "x_uid:" + handle.lower()
    uid = store.get(key) or ""
    if uid:
        return uid, 0
    u = xf.user(handle)
    uid = voice._user_id(u)
    if uid:
        store.put(key, uid)
    return uid, 1


def read_timeline(xf, store, handle, with_handle_fallback=False):
    """-> (tweets, calls used, note). Raises XfluxError on a failing call (the caller decides). tweets: [{id, text, created_at, likes, url}]"""
    uid, calls = uid_for(xf, store, handle)
    if not uid:
        return [], calls, "no id found for @%s" % handle
    tweets, _, _ = xf.timeline(uid)
    calls += 1
    note = ""
    if not tweets and with_handle_fallback:
        tweets, _, _ = xf.timeline(handle)                  # the timeline by handle works for some accounts and not for others
        calls += 1
        note = "(by handle)"
    return tweets, calls, note


def refresh(store, xf, handles, log=print, max_calls=None, reserve=None):
    """Reads the timelines of the listed creators in turn, starting where the last night stopped; keeps their posts for the spotlight.
    -> {"read": [handles], "posts": n, "calls": n, "errors": [str], "left": n}"""
    max_calls = MAX_CREATOR_CALLS if max_calls is None else max_calls
    reserve = RESERVE if reserve is None else reserve
    out = {"read": [], "posts": 0, "calls": 0, "errors": []}
    if not handles:
        return dict(out, left=xf.remaining())
    start = int(store.get("creators_cursor", "0") or 0) % len(handles)
    order = handles[start:] + handles[:start]
    done = 0
    for h in order:
        need = 1 if store.get("x_uid:" + h.lower()) else 2
        if out["calls"] + need > max_calls or xf.remaining() - need < reserve:
            break
        try:
            tweets, used, _ = read_timeline(xf, store, h)
        except Exception as err:
            out["calls"] += need
            out["errors"].append("@%s: %s" % (h, str(err)[:90]))
            done += 1
            if getattr(err, "kind", "") in ("cap", "no_key"):
                break
            continue
        out["calls"] += used
        keep = [t for t in tweets if not t["text"].startswith("RT @")]
        store.add_creator_posts(h, keep)
        out["read"].append(h)
        out["posts"] += len(keep)
        done += 1
    store.put("creators_cursor", (start + done) % len(handles))
    log("creators: read %d of %d creator timeline(s) (%d posts, %d xflux calls, %d left today)%s" % (
        len(out["read"]), len(handles), out["posts"], out["calls"], xf.remaining(), ("; problems: " + "; ".join(out["errors"][:3])) if out["errors"] else ""))
    return dict(out, left=xf.remaining())


def search_allowed(store, today):
    """Search is only a fallback: not again for 3 days after it failed."""
    failed = store.get("x_search_failed")
    if not failed:
        return True
    try:
        return (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(failed)).days >= SEARCH_RETRY_DAYS
    except ValueError:
        return True


def search_failed(store, today):
    store.put("x_search_failed", today)


def search_worked(store):
    store.put("x_search_failed", "")
