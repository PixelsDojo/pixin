"""First job: study the existing Pixels Dojo X posts (through xflux, read-only, inside its cap) and draft a VOICE GUIDE for the owner's approval.
The draft goes into the numbered list as a "Voice guide" item; yes saves it and every later draft follows it."""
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


def study(xf, max_calls=MAX_CALLS, log=None):
    """Reads the timeline page by page (each page is one xflux call). -> (posts, calls_used, problem).
    When the timeline answers but no post is recognised, the SHAPE of the answer goes to the log (keys and types only, no values) and the account's posts are
    searched once instead (from:<handle>), so a different timeline format does not leave the guide unwritten."""
    log = log or (lambda m: None)
    posts, cursor, calls = [], None, 0
    while calls < max_calls and xf.remaining() > 3:           # always leave a few calls of the day's cap for the night's own research
        try:
            tweets, cursor, raw = xf.timeline(HANDLE, cursor)
        except Exception as err:
            return posts, calls, str(err)[:200]
        calls += 1
        got = own_posts(tweets)
        if not tweets and calls == 1:
            log("voice_guide: the timeline answered but no post was recognised. structure: " + xflux_mod.describe(raw))
            try:
                tweets, cursor, raw = xf.search("from:" + HANDLE)
                calls += 1
            except Exception as err:
                return posts, calls, "timeline: no posts recognised; search from:%s: %s" % (HANDLE, str(err)[:120])
            got = own_posts(tweets)
            if not tweets:
                log("voice_guide: the search found no post either. structure: " + xflux_mod.describe(raw))
        posts += got
        if not cursor or len(posts) >= 80:
            break
    return posts, calls, ""


def draft_guide(posts, log=None):
    sample = "\n".join("- " + p.replace("\n", " ")[:280] for p in posts[:60])
    prompt = ("TASK: VOICE_GUIDE\nBelow are real posts from the Pixels Dojo X account. Write a VOICE GUIDE of at most 300 words that another writer can follow: tone, how "
              "posts open and close, sentence length, how emojis, abbreviations (gm, lfg, wagmi, idk, tldr) and hashtags are used, how links and tags are placed, words "
              "they use and words they never use, and 3 short example patterns (not copies). Describe only what the posts show.\n\nPOSTS:\n" + sample)
    res = llm.complete("You analyse writing style. Be concrete and brief.", prompt, max_tokens=700, temperature=0.2, log=log)
    return res
