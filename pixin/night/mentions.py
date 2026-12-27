"""@pixelsdojo mention replies. Standard library only.

At most 1 reply per tagged post, persisted in SQLite. Never replies to @pixelsdojo itself.
Skips spam and bot loops. Replies in the same language as the mention, strictly under 280
characters, in Pixin's SOUL.md voice. Replies are written fresh each time.

Default: queue a draft on Telegram with Read / Yes / No / Edit. Auto-reply only when
PIXIN_MENTION_AUTO_REPLY is explicitly on.
"""
import json
import os
import re

from . import calendar, dojo_picks, llm, rules, telegram, xpost

PIXIN_DEFAULT = "pixelsdojo"
SEEN = "mention"
AUTO_ENV = "PIXIN_MENTION_AUTO_REPLY"
MAX_CHARS = 279  # strictly under 280; @pixelsdojo has no blue tick
SPAM_RE = re.compile(
    r"(?i)\b(follow\s*back|follow4follow|f4f|sub4sub|giveaway|airdrop|whitelist|"
    r"dm me|check my (?:page|profile)|free nitro|crypto pump)\b")
BOT_RE = re.compile(r"(?i)\b(i am a bot|this is an automated|auto[- ]?reply)\b")


def pixin_handle(env=None):
    env = os.environ if env is None else env
    return (env.get("PIXIN_X_HANDLE") or PIXIN_DEFAULT).strip().lstrip("@").lower() or PIXIN_DEFAULT


def auto_reply_on(env=None):
    env = os.environ if env is None else env
    return (env.get(AUTO_ENV) or "").strip().lower() in ("on", "1", "true", "yes")


def tweet_id(mention):
    return str((mention or {}).get("id") or (mention or {}).get("tid") or "").strip()


def author_handle(mention):
    raw = (mention or {}).get("handle") or (mention or {}).get("username") or ""
    if not raw:
        url = (mention or {}).get("url") or ""
        m = re.search(r"(?:twitter|x)\.com/([A-Za-z0-9_]{1,15})/status/", url, re.I)
        raw = m.group(1) if m else ""
    return str(raw).strip().lstrip("@").lower()


def mention_url(mention):
    url = ((mention or {}).get("url") or "").strip()
    if url.startswith("http"):
        return url
    handle, tid = author_handle(mention), tweet_id(mention)
    if handle and tid:
        return "https://twitter.com/%s/status/%s" % (handle, tid)
    return ""


def tags_pixin(text, handle=None):
    h = handle or pixin_handle()
    return bool(re.search(r"(?i)(?<![A-Za-z0-9_])@%s\b" % re.escape(h), text or ""))


def is_self(mention, handle=None):
    return author_handle(mention) == (handle or pixin_handle())


def is_spam_or_loop(mention):
    text = (mention or {}).get("text") or ""
    if dojo_picks.is_spam(text) or SPAM_RE.search(text) or BOT_RE.search(text):
        return True
    handle = author_handle(mention)
    if handle.endswith("bot") or handle in ("pixelsdojo",):
        return True
    # a reply that only tags Pixin and another bot, with almost no other words
    words = re.findall(r"[A-Za-zÀ-ÿ]{2,}", re.sub(r"[@#]\w+|https?://\S+", " ", text))
    if tags_pixin(text) and len(words) < 2:
        return True
    return False


def already_handled(store, tid):
    if not tid:
        return True
    row = store.one("SELECT tweet_id, status FROM mention_replies WHERE tweet_id = ?", (tid,))
    return bool(row)


def claim(store, mention, status="claimed"):
    """Insert the mention row first so a restart never double-replies. -> True if this caller owns it."""
    tid = tweet_id(mention)
    if not tid:
        return False
    if already_handled(store, tid):
        return False
    try:
        store.exec(
            "INSERT INTO mention_replies (tweet_id, handle, text, reply, language, status, reply_tweet_id, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (tid, author_handle(mention), ((mention or {}).get("text") or "")[:500], "", "", status, "",
             store_mod_now()))
        return True
    except Exception:
        return False


def store_mod_now():
    from .store import now_iso
    return now_iso()


def set_status(store, tid, status, reply=None, language=None, reply_tweet_id=None):
    store.exec(
        "UPDATE mention_replies SET status = ?, reply = COALESCE(?, reply), language = COALESCE(?, language), "
        "reply_tweet_id = COALESCE(?, reply_tweet_id) WHERE tweet_id = ?",
        (status, reply, language, reply_tweet_id, tid))


def soul_text():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(here, "SOUL.md")
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return rules.baseline_voice()


def detect_language(text):
    return dojo_picks.detect_language(text)


def reply_prompt(mention, language):
    """The writer prompt. Tests inspect this for language matching."""
    lang = language or "en"
    return (
        "TASK: MENTION REPLY\n"
        "A player tagged @%s on X. Write ONE reply.\n"
        "Reply in the SAME language as the mention. The mention language is: %s.\n"
        "Stay strictly under 280 characters. The account has no blue tick.\n"
        "Use Pixin's voice from the system notes: cheeky apprentice, calm scout, quiet min-maxer.\n"
        "Do not copy a stock reply. Do not invent game facts. If you do not know, say so briefly.\n"
        "Never start with a catchphrase. Reply with the reply text only.\n\n"
        "MENTION FROM @%s:\n%s" % (pixin_handle(), lang, author_handle(mention) or "player",
                                  ((mention or {}).get("text") or "")[:500])
    )


def clip_reply(text):
    t = rules.clean(text or "")
    t = re.sub(r"\s+", " ", t).strip()
    if rules.tweet_len(t) <= MAX_CHARS:
        return t
    cut = t[:MAX_CHARS]
    sp = cut.rfind(" ")
    if sp >= MAX_CHARS // 2:
        cut = cut[:sp]
    return cut.rstrip(" ,;:")


def draft_reply(mention, complete=None, language=None):
    """-> {text, language, prompt, writer}. The writer produces the reply; nothing is copied from a stock list."""
    lang = language or detect_language((mention or {}).get("text") or "")
    if lang in ("", "und"):
        lang = "en"
    prompt = reply_prompt(mention, lang)
    system = soul_text()
    writer_name = ""
    raw = ""
    fn = complete
    if fn is None:
        try:
            fn = llm.complete
        except Exception:
            fn = None
    if fn:
        res = fn(system, prompt, max_tokens=180, temperature=0.5)
        raw = (res.get("text") if isinstance(res, dict) else str(res)) or ""
        if isinstance(res, dict) and res.get("provider"):
            writer_name = "%s/%s" % (res.get("provider"), res.get("model") or "")
    text = clip_reply(raw)
    if not text:
        raise RuntimeError("no reply text from the writer")
    if rules.tweet_len(text) >= 280:
        text = clip_reply(text)
    return {"text": text, "language": lang, "prompt": prompt, "writer": writer_name, "system": system}


def keyboard_for(item):
    return telegram.draft_keyboard(item)


def queue_telegram(store, day, mention, draft, bot=None, log=None):
    log = log or (lambda m: None)
    tid = tweet_id(mention)
    topic = "mention reply @%s" % (author_handle(mention) or "player")
    payload = {"reply_to": tid, "mention_url": mention_url(mention), "language": draft["language"],
               "handle": author_handle(mention), "facts": (mention.get("text") or "")[:500]}
    item_id = store.add_item(day, "mention", "mention_reply", "X", topic, draft["text"],
                             link=mention_url(mention), writer=draft.get("writer") or "",
                             flags=["reply in %s" % draft["language"], "under 280 characters"],
                             payload=payload)
    store.number_items(day)
    item = store.item(item_id)
    set_status(store, tid, "queued", reply=draft["text"], language=draft["language"])
    if bot:
        n = (item or {}).get("number") or "?"
        body = ("A player tagged @%s on X.\n%s\n\nDraft reply (%s, %d characters):\n%s\n\n"
                "Read / Yes / No / Edit. Number %s." % (
                    pixin_handle(), mention_url(mention), draft["language"],
                    rules.tweet_len(draft["text"]), draft["text"], n))
        try:
            bot.send(body, reply_markup=keyboard_for(item) if item and item.get("number") else None)
        except Exception as err:
            log("mention telegram: %s" % str(err)[:80])
    return item_id


def post_reply(store, mention, text, env=None, poster=None, log=None):
    log = log or (lambda m: None)
    env = os.environ if env is None else env
    tid = tweet_id(mention)
    body = clip_reply(text)
    if rules.tweet_len(body) >= 280:
        raise ValueError("reply is not under 280 characters")
    if not xpost.enabled(env) or xpost.missing(env):
        return None, "X posting is off, so the reply was not sent."
    p = poster or xpost.Poster(env, store=store)
    new_id = p.tweet(body, reply_to=tid)
    set_status(store, tid, "replied", reply=body, reply_tweet_id=str(new_id))
    log("mention: replied to %s" % tid)
    return str(new_id), "Replied on X."


def handle_mention(store, mention, day=None, bot=None, complete=None, env=None, poster=None, log=None):
    """Process one mention. -> status string. Never replies twice."""
    log = log or (lambda m: None)
    env = os.environ if env is None else env
    day = day or store.get("list_day") or calendar.day_str(calendar.now_sast())
    tid = tweet_id(mention)
    if not tid:
        return "no-id"
    if is_self(mention):
        if claim(store, mention, status="skipped"):
            set_status(store, tid, "skipped")
        return "self"
    if not tags_pixin((mention or {}).get("text") or ""):
        return "not-a-mention"
    if is_spam_or_loop(mention):
        if claim(store, mention, status="skipped"):
            set_status(store, tid, "skipped")
        return "spam"
    if not claim(store, mention, status="claimed"):
        return "duplicate"
    try:
        draft = draft_reply(mention, complete=complete)
    except Exception as err:
        set_status(store, tid, "failed")
        log("mention draft failed: %s" % str(err)[:100])
        return "failed"
    if auto_reply_on(env) and xpost.enabled(env) and not xpost.missing(env):
        try:
            post_reply(store, mention, draft["text"], env=env, poster=poster, log=log)
            return "replied"
        except Exception as err:
            log("mention auto-reply failed: %s" % str(err)[:100])
            queue_telegram(store, day, mention, draft, bot=bot, log=log)
            return "queued"
    queue_telegram(store, day, mention, draft, bot=bot, log=log)
    return "queued"


def scan(store, xf=None, bot=None, day=None, complete=None, env=None, poster=None, log=None, mentions=None):
    """Scan @pixelsdojo mentions and handle each at most once. -> counts dict."""
    log = log or (lambda m: None)
    env = os.environ if env is None else env
    found = list(mentions or [])
    if not found and xf and getattr(xf, "key", None) and xf.remaining() > 0:
        query = "@%s -from:%s" % (pixin_handle(env), pixin_handle(env))
        try:
            tweets, _, _ = xf.search(query)
            found = tweets
        except Exception as err:
            log("mention scan: %s" % str(err)[:100])
            found = []
    counts = {"seen": 0, "queued": 0, "replied": 0, "skipped": 0, "duplicate": 0}
    for m in found:
        if "handle" not in m:
            m = dict(m, handle=author_handle(m))
        status = handle_mention(store, m, day=day, bot=bot, complete=complete, env=env, poster=poster, log=log)
        counts["seen"] += 1
        if status in counts:
            counts[status] += 1
        elif status in ("self", "spam", "not-a-mention", "failed", "no-id"):
            counts["skipped"] += 1
    if counts["seen"]:
        log("mentions: %s" % json.dumps(counts))
    return counts


def approve_reply(store, item, env=None, poster=None, log=None):
    """Owner tapped Yes on a queued mention reply. Posts at most once."""
    payload = item.get("payload") or {}
    tid = str(payload.get("reply_to") or "")
    mention = {"id": tid, "handle": payload.get("handle"), "url": payload.get("mention_url"),
               "text": payload.get("facts") or ""}
    row = store.one("SELECT status, reply_tweet_id FROM mention_replies WHERE tweet_id = ?", (tid,)) if tid else None
    if row and row["status"] == "replied":
        return "Already replied to that mention."
    try:
        new_id, msg = post_reply(store, mention, item.get("text") or "", env=env, poster=poster, log=log)
    except Exception as err:
        return "I could not send that reply just now (%s). It stays approved so you can post it by hand." % str(err)[:80]
    if not new_id:
        return msg + " The reply is in Ready to post."
    return "Replied on X: %s" % xpost.link_for(new_id)


def reject_reply(store, item):
    tid = str(((item.get("payload") or {}).get("reply_to")) or "")
    if tid:
        set_status(store, tid, "skipped")
    return "skipped"


def edit_reply(item, instruction, complete=None):
    """Rewrite a mention reply. Keeps the mention language and the 280-character cap."""
    payload = item.get("payload") or {}
    lang = payload.get("language") or detect_language(payload.get("facts") or "")
    mention = {"id": payload.get("reply_to"), "handle": payload.get("handle"),
               "text": payload.get("facts") or "", "url": payload.get("mention_url")}
    prompt = (reply_prompt(mention, lang) +
              "\n\nCURRENT DRAFT:\n%s\n\nOWNER ASKED: %s\nRewrite the reply. Same language. Under 280 characters. Reply text only."
              % (item.get("text") or "", instruction))
    fn = complete or llm.complete
    res = fn(soul_text(), prompt, max_tokens=180, temperature=0.4)
    text = clip_reply((res.get("text") if isinstance(res, dict) else str(res)) or "")
    writer_name = ""
    if isinstance(res, dict) and res.get("provider"):
        writer_name = "%s/%s" % (res.get("provider"), res.get("model") or "")
    flags = []
    if rules.tweet_len(text) >= 280:
        flags.append("reply is not under 280 characters")
    return {"text": text, "writer": writer_name, "flags": flags}
