"""Dojo Picks (X Post of the Week): score creator posts in any language, nominate on Telegram, publish through the wiki door.
Standard library only. No canned example posts."""
import datetime
import json
import re

from . import llm, site_publish

SEEN = "dojo-pick"
PENDING = "pick_nom_"
PAGE = "https://www.pixelsdojo.xyz/tweets"
SKIP_RE = re.compile(
    r"(?i)\b(giveaway|give away|raffle|airdrop|whitelist|wl spot|retweet to win|rt to win|like and rt|"
    r"follow (?:me|us) (?:and|&) (?:like|rt)|drop your (?:wallet|address)|engage(?:ment)? bait)\b")
VALUE_RE = re.compile(
    r"(?i)\b(guide|tip|tips|how to|walkthrough|event|quest|farm|layout|build|art|drew|drawn|milestone|"
    r"reached|level|recipe|craft|update|patch|tutorial|showcase)\b")
LANG_HINTS = (
    ("tl", re.compile(r"(?i)\b(ang|mga|nang|ako|ikaw|siya|natin|namin|hindi|ito|iyan|para sa|sa mga)\b")),
    ("es", re.compile(r"(?i)\b(el|los|las|una|para|porque|también|también|juego|granja|consejo)\b")),
    ("pt", re.compile(r"(?i)\b(não|você|uma|para|porque|também|jogo|fazenda|dica|obrigado)\b")),
    ("id", re.compile(r"(?i)\b(yang|dan|untuk|dengan|tidak|saya|kamu|permainan|ladang|tips)\b")),
)


def week_info(day):
    d = datetime.date.fromisoformat(str(day)[:10])
    iso = d.isocalendar()
    monday = d - datetime.timedelta(days=d.weekday())
    sunday = monday + datetime.timedelta(days=6)
    return iso[1], "%s to %s" % (monday.isoformat(), sunday.isoformat())


def featured_urls(door):
    urls = set()
    if not door or not hasattr(door, "list_picks"):
        return urls
    try:
        rows = (door.list_picks() or {}).get("picks") or []
    except Exception:
        return urls
    for p in rows:
        u = _norm_url(p.get("tweet_url") or p.get("url") or "")
        if u:
            urls.add(u)
    return urls


def _norm_url(url):
    u = (url or "").strip().split("?")[0].rstrip("/")
    u = re.sub(r"https?://(?:www\.)?(?:twitter|x)\.com/", "https://x.com/", u, flags=re.I)
    return u.lower()


def is_spam(text):
    t = text or ""
    if SKIP_RE.search(t):
        return True
    tags = re.findall(r"#\w+", t)
    if len(tags) >= 6:
        return True
    if t.lstrip().startswith("RT @"):
        return True
    return False


def detect_language(text):
    raw = re.sub(r"https?://\S+", " ", text or "")
    raw = re.sub(r"[@#]\w+", " ", raw)
    letters = re.findall(r"[A-Za-zÀ-ÿ]", raw)
    if not letters:
        return "en"
    scores = []
    for code, rx in LANG_HINTS:
        scores.append((len(rx.findall(raw)), code))
    scores.sort(reverse=True)
    if scores[0][0] >= 2:
        return scores[0][1]
    ascii_letters = sum(1 for c in letters if "A" <= c.upper() <= "Z")
    if ascii_letters / float(len(letters)) >= 0.9:
        return "en"
    return "und"


def clip_summary(text, n=140):
    t = re.sub(r"\s+", " ", (text or "").strip())
    return t if len(t) <= n else t[: n - 1] + "…"


def describe(text, complete=None):
    """-> (language, english_summary). Uses a model when one is given; otherwise heuristics. Never invents a post."""
    lang = detect_language(text)
    summary = clip_summary(text) if lang == "en" else ""
    fn = complete
    if fn is None:
        try:
            fn = llm.complete
        except Exception:
            fn = None
    if fn:
        prompt = ("Read the X post below. It may be written in any language.\n"
                  "Reply with JSON only, keys language and english_summary.\n"
                  "language is the ISO 639-1 code of the post.\n"
                  "english_summary is one English sentence saying what the creator shared.\n"
                  "Do not add facts that are not in the post.\n\nPOST:\n%s" % (text or "")[:800])
        try:
            res = fn("You label X posts. Reply with JSON only.", prompt, max_tokens=180, temperature=0.1)
            data = _parse_json(res.get("text") if isinstance(res, dict) else res)
            if data.get("language"):
                lang = re.sub(r"[^a-z]", "", str(data["language"]).lower())[:8] or lang
            if data.get("english_summary"):
                summary = clip_summary(str(data["english_summary"]), 200)
        except Exception:
            pass
    if not summary:
        summary = clip_summary(text)
    if lang == "und":
        lang = detect_language(text)
        if lang == "und":
            lang = "en" if summary == clip_summary(text) and detect_language(text) == "en" else "und"
    return lang or "en", summary


def _parse_json(text):
    raw = (text or "").strip()
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def score(post):
    text = post.get("text") or ""
    if is_spam(text) or (text.lstrip().startswith("@") and not VALUE_RE.search(text)):
        return -1
    if len(text.strip()) < 24:
        return -1
    likes = int(post.get("likes") or 0)
    value = 8 if VALUE_RE.search(text) else 0
    length = min(len(text), 280) / 40.0
    return likes + value + length


def candidates(store, door=None, day=None, days=7):
    featured = featured_urls(door)
    now = None
    if day:
        now = datetime.datetime.combine(datetime.date.fromisoformat(str(day)[:10]), datetime.time(12, 0))
    rows = store.creator_posts(days=days, limit=80, now=now)
    out = []
    for r in rows:
        url = r.get("url") or ("https://twitter.com/%s/status/%s" % (r["handle"], r["tid"]))
        if _norm_url(url) in featured:
            continue
        if store.seen(SEEN, _norm_url(url)) or store.seen(SEEN, str(r["tid"])):
            continue
        s = score(r)
        if s < 0:
            continue
        out.append(dict(r, url=url, score=s))
    out.sort(key=lambda x: (-x["score"], -int(x.get("likes") or 0)))
    return out


def best(store, door=None, day=None):
    rows = candidates(store, door, day)
    return rows[0] if rows else None


def remember(store, nom_id, info):
    store.put(PENDING + str(int(nom_id)), json.dumps(info))


def recalled(store, nom_id):
    raw = store.get(PENDING + str(int(nom_id)))
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def next_id(store):
    n = int(store.get("pick_nom_n", "0") or 0) + 1
    store.put("pick_nom_n", str(n))
    return n


def keyboard(nom_id):
    n = int(nom_id)
    return {"inline_keyboard": [[
        {"text": "Feature on Dojo Picks", "callback_data": "pf:%d" % n},
        {"text": "Skip", "callback_data": "ps:%d" % n},
    ]]}


def card_text(info):
    lines = ["Dojo Picks nomination",
             "Creator: @%s" % info.get("handle"),
             "Language: %s" % (info.get("language") or "en")]
    if info.get("english_summary"):
        lines.append("English summary: %s" % info["english_summary"])
    lines.append(info.get("url") or "")
    return "\n".join(lines)


def nominate(store, door=None, bot=None, day=None, log=None, complete=None):
    """Pick one creator post and either publish it (auto) or ask on Telegram. At most one open nomination at a time.
    -> the nomination info, or None."""
    log = log or (lambda m: None)
    day = day or datetime.date.today().isoformat()
    open_id = store.get("pick_nom_open")
    if open_id:
        prev = recalled(store, open_id)
        if prev and prev.get("status") == "pending":
            return prev
    pick = best(store, door, day)
    if not pick:
        log("dojo picks: no candidate this scan")
        return None
    lang, summary = describe(pick.get("text") or "", complete=complete)
    week_number, week_dates = week_info(day)
    nom_id = next_id(store)
    info = {"id": nom_id, "tid": str(pick["tid"]), "handle": pick["handle"], "url": pick["url"],
            "text": (pick.get("text") or "")[:400], "language": lang, "english_summary": summary,
            "week_number": week_number, "week_dates": week_dates, "status": "pending"}
    remember(store, nom_id, info)
    store.mark_seen(SEEN, str(pick["tid"]))
    store.mark_seen(SEEN, _norm_url(pick["url"]))
    mode = site_publish.mode_of(door)
    if mode == "auto":
        ok, msg = publish(door, info, approved_by="auto")
        info["status"] = "featured" if ok else "pending"
        remember(store, nom_id, info)
        _say(bot, msg if ok else (card_text(info) + "\n" + msg), reply_markup=None if ok else keyboard(nom_id))
        if not ok:
            store.put("pick_nom_open", str(nom_id))
        log("dojo picks: auto %s @%s" % ("featured" if ok else "held", pick["handle"]))
        return info
    store.put("pick_nom_open", str(nom_id))
    extra = "\nTap Feature on Dojo Picks to add it, or Skip." if mode != "off" else "\nPublishing is off, so I did not add it."
    markup = keyboard(nom_id) if mode != "off" else None
    _say(bot, card_text(info) + extra, reply_markup=markup)
    log("dojo picks: nominated @%s (%s)" % (pick["handle"], lang))
    return info


def publish(door, info, approved_by="telegram"):
    if not door or not hasattr(door, "create_pick"):
        return False, "The site cannot take Dojo Picks right now."
    try:
        res = door.create_pick(
            tweet_url=info.get("url"), tweet_username=info.get("handle"),
            tweet_snippet=(info.get("text") or "")[:280], language=info.get("language") or "en",
            english_summary=info.get("english_summary") or "", week_number=info.get("week_number"),
            week_dates=info.get("week_dates") or "", is_winner=True, approved_by=approved_by)
    except Exception as err:
        status = getattr(err, "status", None)
        if status == 404:
            return False, "The Dojo Picks page is not ready on the site yet. Nothing was added."
        if status == 403:
            return False, "The site did not allow adding this pick just now. You can add it by hand on the site."
        return False, "The site could not add this pick just now. Try again in a few minutes."
    if not isinstance(res, dict) or not res.get("ok"):
        return False, "The site could not add this pick just now. Try again in a few minutes."
    url = res.get("url") or PAGE
    return True, "Featured on Dojo Picks: %s" % url


def tap_feature(store, nom_id, door=None):
    info = recalled(store, nom_id)
    if not info:
        return "I could not find that nomination."
    if info.get("status") == "featured":
        return "Already featured: %s" % PAGE
    if info.get("status") == "skipped":
        return "That nomination was skipped."
    ok, msg = publish(door, info, approved_by="telegram")
    if ok:
        info["status"] = "featured"
        remember(store, nom_id, info)
        if store.get("pick_nom_open") == str(nom_id):
            store.put("pick_nom_open", "")
    return msg


def tap_skip(store, nom_id):
    info = recalled(store, nom_id)
    if not info:
        return "I could not find that nomination."
    if info.get("status") == "featured":
        return "Already featured: %s" % PAGE
    info["status"] = "skipped"
    remember(store, nom_id, info)
    if store.get("pick_nom_open") == str(nom_id):
        store.put("pick_nom_open", "")
    return "Skipped. I will not feature that post."


def _say(bot, text, reply_markup=None):
    if not bot:
        return
    try:
        bot.send(text, reply_markup=reply_markup)
    except Exception:
        pass
