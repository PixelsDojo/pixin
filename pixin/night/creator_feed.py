"""Reading X through xflux WITHOUT its tweet search (which fails with HTTP 502 on xflux's side): the timelines of the creators the owner listed in the site's
Pixin tab, and of the official account. A timeline is read BY HANDLE (GET /users/<handle>/tweets?limit=N, 1 call per read, no id lookup; xflux's docs). Ids are not used any more.
The day's 25 calls are shared: the official account first, then the creators in turn (a few each night, round robin), and a reserve is always left.
Search stays only as a fallback, and is not tried again for 3 days after it failed."""
import datetime
import os

from . import voice

OFFICIAL = os.environ.get("PIXIN_OFFICIAL_HANDLE", "pixels_online")
RESERVE = int(os.environ.get("PIXIN_XFLUX_RESERVE", "4") or 4)                 # calls of the daily cap that are never spent on reading creators
MAX_CREATOR_CALLS = int(os.environ.get("PIXIN_CREATOR_CALLS", "8") or 8)        # per night, user lookups included
SEARCH_RETRY_DAYS = 3


def read_timeline(xf, store, handle, with_handle_fallback=False):
    """-> (tweets, calls used, note). Raises XfluxError on a failing call (the caller decides). tweets: [{id, text, created_at, likes, url}]. One call, by handle."""
    tweets, _, _ = xf.timeline(handle)
    return tweets, 1, ""


def owner_handle():
    return (os.environ.get("PIXIN_OWNER_X_HANDLE") or "lizzylizzysims").strip().lstrip("@") or "lizzylizzysims"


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
        need = 1
        if out["calls"] + need > max_calls or xf.remaining() - need < reserve:
            break
        try:
            tweets, used, _ = read_timeline(xf, store, h)
        except Exception as err:
            if getattr(err, "kind", "") == "rate_limit" or getattr(err, "status", None) == 429:
                out["errors"].append("@%s: rate limit, skipped" % h)
                log("creators: xflux rate limit on @%s; skipping this creator and continuing with the rest." % h)
                sleeper = getattr(xf, "sleep", None)
                if sleeper:
                    sleeper(12)
                done += 1
                continue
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


FIX_MARK = "xflux_paths_fixed_2026_11_30"
OLD_KEYS = ("x_search_failed", "voice_route", "voice_xflux_empty")


def clear_old_blocks(store, log=print):
    """ONCE (after the path fix): the 3-day block on search, the remembered voice route ('id'), the 'xflux was empty' mark, the stored numeric ids and the retry marks of the broken days are
    forgotten, so tonight really tries the corrected calls. Returns True when it cleared something."""
    if store.get(FIX_MARK):
        return False
    for k in OLD_KEYS:
        store.put(k, "")
    store.exec("DELETE FROM meta WHERE key LIKE 'x_uid:%' OR key LIKE 'x_retry:%'")
    store.put(FIX_MARK, "yes")
    log("x_research: the xflux paths were corrected (timeline by handle, /search); the old blocks (search 3-day wait, remembered ids and routes) are cleared")
    return True
