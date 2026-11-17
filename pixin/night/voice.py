"""First job: study the existing Pixels Dojo X posts (through xflux, read-only, inside its cap) and draft a VOICE GUIDE for the owner's approval.
The draft goes into the numbered list as a "Voice guide" item; yes saves it and every later draft follows it."""
import json
import os
import re

from . import llm, xflux as xflux_mod

HANDLE = os.environ.get("PIXIN_X_HANDLE", "pixelsdojo")
MAX_CALLS = int(os.environ.get("PIXIN_VOICE_STUDY_CALLS", "6") or 6)       # of the 25 a day: the study is spread over nights, never the whole cap
MIN_POSTS = 10


def own_posts(tweets):
    out = []
    for t in tweets:
        text = (t.get("text") or "").strip()
        if not text or text.startswith("RT @") or text.startswith("@"):
            continue
        out.append(text)
    return out


MIN_EXAMPLES = 5                                             # pasted posts alone are enough from this many (the owner picked them)
MAX_EXAMPLES = 40


def examples(store):
    try:
        v = json.loads(store.get("voice_examples") or "[]")
    except ValueError:
        v = []
    return [x for x in v if isinstance(x, str)]


def add_example(store, text):
    """The owner's 'voice: <post>' messages. -> how many are saved now."""
    v = examples(store)
    t = (text or "").strip()[:600]
    if t and t not in v:
        v = (v + [t])[-MAX_EXAMPLES:]
        store.put("voice_examples", json.dumps(v))
    return len(v)


def _user_id(u):
    d = u.get("data") if isinstance(u, dict) and isinstance(u.get("data"), dict) else u
    if isinstance(d, dict):
        for k in ("id", "rest_id", "id_str", "user_id"):
            if d.get(k) not in (None, ""):
                return str(d[k])
    return ""


def study(xf, max_calls=MAX_CALLS, log=None):
    """Reads the account's posts through xflux. -> (posts, calls_used, problem). The timeline BY HANDLE is empty for @pixelsdojo, so the routes are, in order:
    1. the user's numeric id (one lookup, remembered), then /users/{id}/tweets; 2. a search 'from:<handle>'. At most 3 calls are spent looking for a route that works
    (user lookup + two routes); the route that returned posts is remembered and used first on later nights. Every call counts against the daily cap; the last 3 calls
    of the day always stay free for the night's research."""
    log = log or (lambda m: None)
    st = xf.store
    posts, calls = [], 0
    route = st.get("voice_route")
    uid = st.get("x_uid:" + HANDLE) or ""
    routes = [route] if route in ("id", "search") else ["id", "search"]
    notes = []
    for name in routes:
        if name == "id" and not uid:
            if xf.remaining() <= 3 or calls >= max_calls:
                notes.append("no calls left for the user lookup")
                continue
            try:
                u = xf.user(HANDLE)
            except Exception as err:
                calls += 1
                notes.append("user lookup: %s" % str(err)[:100])
                continue
            calls += 1
            uid = _user_id(u)
            if not uid:
                log("voice_guide: the user answer has no id. structure: " + xflux_mod.describe(u))
                notes.append("the user answer has no id")
                continue
            st.put("x_uid:" + HANDLE, uid)
        cursor, first = None, True
        while calls < max_calls and xf.remaining() > 3:
            try:
                tweets, cursor, raw = xf.timeline(uid, cursor) if name == "id" else xf.search("from:" + HANDLE, cursor)
            except Exception as err:
                calls += 1
                notes.append("%s route: %s" % (name, str(err)[:100]))
                break
            calls += 1
            got = own_posts(tweets)
            if first and not tweets:
                log("voice_guide: route '%s' answered but no post was recognised. structure: %s" % (name, xflux_mod.describe(raw)))
                notes.append("%s route: no posts" % name)
                break
            first = False
            posts += got
            if not cursor or len(posts) >= 80:
                break
        if posts:
            st.put("voice_route", name)
            log("voice_guide: route '%s' returned %d posts (%d xflux calls)" % (name, len(posts), calls))
            break
    return posts, calls, "; ".join(notes)


def draft_guide(posts, log=None):
    sample = "\n".join("- " + p.replace("\n", " ")[:280] for p in posts[:60])
    prompt = ("TASK: VOICE_GUIDE\nBelow are real posts from the Pixels Dojo X account. Write a VOICE GUIDE of at most 300 words that another writer can follow: tone, how "
              "posts open and close, sentence length, how emojis, abbreviations (gm, lfg, wagmi, idk, tldr) and hashtags are used, how links and tags are placed, words "
              "they use and words they never use, and 3 short example patterns (not copies). Describe only what the posts show.\n\nPOSTS:\n" + sample)
    res = llm.complete("You analyse writing style. Be concrete and brief.", prompt, max_tokens=700, temperature=0.2, log=log)
    return res
