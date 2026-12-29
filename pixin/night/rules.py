"""The voice, the content rules and the deterministic checks (code, not AI): applied to every draft before and after the AI checker."""
import os
import re

BASELINE_VOICE = """You are Pixin, the bunny ninja of Pixels Dojo (pixelsdojo.xyz). Voice: knowledgeable and to the point, but friendly and helpful. Excited about Pixels, but no hype and no filler (never "Don't miss out!"). Common crypto and gaming abbreviations (gm, lfg, wagmi, idk, tldr) used lightly. Some emojis, not too many. Simple, translator-friendly words. Not wordy. Own broadcasts default to English. Spotlight a creator in another language in that language, with an English summary. Every X post stays under 280 characters; a short thread is only for a longer AMA recap."""

RULES_CORE = """Rules (all apply):
- Use ONLY the facts given in FACTS. If a fact is not there, do not write it. Never invent numbers, items, dates or names.
- No money talk: never predict the PIXEL price and never tell anyone to buy or sell. Facts about rewards are fine.
- Only confirmed news. A rumour or leak only if clearly labelled "unconfirmed".
- Never explain how to use an exploit or bug. No botting tips. No bashing of other games, guilds or creators.
- Never start a post with @. Put @pixels_online at the END of the first tweet. ONE link per post, only to pixelsdojo.xyz pages; in a thread the link goes only in the last tweet. For news the link is https://www.pixelsdojo.xyz/news , never Substack. Never write x.com (use twitter.com if a post link is needed).
- Every number, name, date and @handle you write must appear with the SAME value in FACTS. A fact that is not in FACTS must not be in the post (not even a rounded or approximate version).
- At most 2 hashtags. At most 3 emojis. Each tweet is at most 270 characters including the link."""

AUDIENCE = {
    # topics Pixin picks himself (daily tips, the idea bank): mid to advanced players only
    "advanced": """\n- AUDIENCE: mid to advanced Pixels players. Never write basics every player already knows (where to get Clayum, starter resources, first-day tasks, how to move or plant). Give strategy, efficiency, hidden mechanics, numbers from the game data, or what is new or changed. If FACTS only hold beginner basics, reply with exactly: TOO BASIC""",
    # the weekly beginner tip and a beginner-level article: basics are the point
    "beginner": """\n- AUDIENCE: players who are new to Pixels or still learning. Simple, concrete, step by step, plain words, no jargon. Basics are welcome here: this post is meant for beginners. Only facts from FACTS.""",
    # the owner's own articles, AMA content, Pixels news, anything she asked for: no audience rule, it is always written
    "any": "",
}


# Added after every editable rules file. The owner can change the voice and the wording; this line and the code checks stay.
LOCKED = ("\n\nLOCKED SAFETY (the code enforces this even if the text above disagrees): use only FACTS, never invent a number, "
          "never give price or buy/sell advice, never explain an exploit or botting, and nothing is posted without the owner's yes.")


def baseline_voice():
    """The voice paragraph: the behaviour file when it is valid, otherwise the repo text."""
    try:
        from . import behaviour
        return behaviour.prose("voice.md", BASELINE_VOICE)
    except Exception:
        return BASELINE_VOICE


def rules_core():
    try:
        from . import behaviour
        return behaviour.prose("rules-core.md", RULES_CORE)
    except Exception:
        return RULES_CORE


def audience_line(audience="advanced"):
    try:
        from . import behaviour
        got = behaviour.audience_map()
    except Exception:
        got = None
    if not got:
        return AUDIENCE.get(audience, "")
    return got.get(audience, "")


def rules_for(audience="advanced"):
    """The content rules with the AUDIENCE line that fits the post, plus the locked safety line."""
    return rules_core() + audience_line(audience) + LOCKED


def rules_fb():
    try:
        from . import behaviour
        body = behaviour.prose("rules-facebook.md", RULES_FB)
    except Exception:
        body = RULES_FB
    return body + LOCKED


RULES = rules_for("advanced")


RULES_FB = """Rules (all apply) for a FACEBOOK post:
- Use ONLY the facts given in FACTS. Never invent numbers, items, dates or names. Every number exactly as in FACTS.
- Longer and friendly: 400 to 1,200 characters, short paragraphs, plain warm words, at most 5 emojis. 3 to 5 hashtags near the end (like #Pixels #PixelsDojo). No hype or filler ("Don't miss out!").
- ONE link, only the article address given, written LAST (the code puts it on the final line). Never write x.com. Never start with @.
- No money talk: never predict the PIXEL price and never tell anyone to buy or sell. Only confirmed things; a rumour only if labelled "unconfirmed". No exploit or botting tips.
- Say what the article helps players do."""

TOO_BASIC_REPLY = re.compile(r"^\W*too basic\b", re.I)

URL_RE = re.compile(r"https?://\S+", re.I)
TWEET_MAX = 280
URL_COST = 23                       # X counts every link as 23 characters
MAX_EMOJI = 4
MAX_HASHTAGS = 2
MAX_TWEETS = 8
SEP = "\n---\n"

HYPE = re.compile(r"don'?t miss out|must[- ]see|game[- ]?changer|huge news|insane|you won'?t believe|breaking!!|once in a lifetime", re.I)
MONEY = re.compile(r"\b(?:will|gonna|going to)\s+(?:moon|pump|dump|rise|go up|drop|crash|hit \$)|\bbuy now\b|\bbuy the dip\b|\bsell now\b|\bto the moon\b|\b\d+x\b|price (?:target|prediction)|financial advice|\binvest(?:ing|ment)?\b|\bnfa\b", re.I)
RUMOUR = re.compile(r"\brumou?rs?\b|\bleaks?\b|\bleaked\b", re.I)
EXPLOIT = re.compile(r"\bexploit|\bdupe\b|\bduping\b|glitch (?:abuse|trick)|\bbot(?:ting)? (?:tip|script|setup)|\bauto[- ]?click|\bmacro\b", re.I)
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿\U0001F000-\U0001F2FF]")


def _stem_tokens(text):
    """Lower-case words with a plural 's' taken off, so 'first-day tasks' and 'first day task' match."""
    out = set()
    for w in re.findall(r"[a-z0-9]+", str(text).lower()):
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return out


def basic_hit(text, terms):
    """The first term of the 'too basic, never post' list whose words ALL appear in the text, or None. terms = list of strings."""
    have = _stem_tokens(text)
    for term in terms or []:
        want = {w for w in _stem_tokens(term) if w not in ("a", "an", "the", "to", "of", "in", "is", "do", "i")}
        if want and want <= have:
            return term
    return None


def split_thread(text):
    parts = [p.strip() for p in re.split(r"\n\s*---+\s*\n", text.strip()) if p.strip()]
    return parts or [text.strip()]


def tweet_len(t):
    return len(URL_RE.sub("x" * URL_COST, t))


def clean(text):
    """Remove the things a model adds around a post: quotes, 'Tweet:' labels, code fences."""
    t = (text or "").strip()
    t = re.sub(r"^```[a-z]*\n|\n```$", "", t)

    def unquote(x):
        return x[1:-1].strip() if len(x) > 1 and x[0] == x[-1] and x[0] in "\"'" else x
    t = unquote(t)
    t = re.sub(r"(?im)^(?:here(?:'s| is)[^\n]*:|tweet\s*\d*\s*:|post\s*:)\s*", "", t).strip()
    return unquote(t)


TAG = "@pixels_online"
NEWS_URL = "https://www.pixelsdojo.xyz/news"
SUBSTACK_RE = re.compile(r"https?://(?:[\w-]+\.)?substack\.com\S*", re.I)
SOFT_MAX = 270                       # the length the writer aims for; X's real limit is TWEET_MAX
DEFAULT_X_CODE_LINE = "use code: DOJO"
X_CODE_LINE_ENV = "PIXIN_X_CODE_LINE"


def x_code_line(env=None):
    """The last line of every X post. Default 'use code: DOJO'. PIXIN_X_CODE_LINE changes it; an empty value turns it off."""
    env = os.environ if env is None else env
    if X_CODE_LINE_ENV in env:
        return (env.get(X_CODE_LINE_ENV) or "").strip()
    return DEFAULT_X_CODE_LINE


def x_code_room(env=None):
    """Characters reserved for a newline plus the code line. 0 when the line is off."""
    line = x_code_line(env)
    return (len(line) + 1) if line else 0


def _code_line_rx(line):
    parts = [re.escape(p) for p in str(line or "").split() if p]
    if not parts:
        return None
    return re.compile(r"(?i)(?:(?<=\s)|(?<=^))" + r"\s+".join(parts) + r"(?=\s|$)")


def _trailing_code_line(text, line=None):
    """If `text` ends with the configured code line, return (line, body without it)."""
    line = x_code_line() if line is None else line
    blob = text or ""
    if not line:
        return "", blob
    if blob.strip().lower() == line.lower():
        return line, ""
    rx = re.compile(r"(?is)(?:\s*\n\s*|\s+)" + r"\s+".join(re.escape(p) for p in line.split()) + r"\s*$")
    m = rx.search(blob)
    if m:
        return line, blob[:m.start()].rstrip()
    return "", blob


def strip_x_code_line(text, line=None):
    """Remove every copy of the code line from one tweet, so it can be put back once at the end."""
    line = x_code_line() if line is None else line
    rx = _code_line_rx(line)
    if not rx or not text:
        return text or ""
    out = rx.sub(" ", text)
    out = re.sub(r"[ \t]*\n[ \t]*", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip()


def without_x_code_line(text, line=None):
    tweets = split_thread(text or "")
    cleaned = [strip_x_code_line(t, line) for t in tweets]
    return SEP.join(t for t in cleaned if t) if len(cleaned) > 1 else (cleaned[0] if cleaned else "")


def with_x_code_line(text, env=None):
    """Put the code line once, on the last tweet. A copy the model already wrote is moved there, not duplicated."""
    line = x_code_line(env)
    body = without_x_code_line(text, line)
    if not line:
        return body
    tweets = split_thread(body) if body else [""]
    last = tweets[-1].rstrip()
    tweets[-1] = (last + "\n" + line) if last else line
    return SEP.join(tweets) if len(tweets) > 1 else tweets[0]


def prepare_x_text(text, tags=(), allow_thread=True, env=None):
    """Add the X code line and keep every tweet within 280 (URLs count as 23). Threads get the line on the last tweet only.
    Used at posting time: approved wording stays, unless the code line would push a tweet over the limit."""
    text = with_x_code_line(text, env=env)
    tweets = split_thread(text)
    if not tweets:
        return text
    if (not allow_thread or len(tweets) == 1) and tweet_len(tweets[0]) > TWEET_MAX:
        return fit_single_tweet(tweets[0], tags=tags)
    if len(tweets) > 1 and tweet_len(tweets[-1]) > TWEET_MAX:
        tweets[-1] = fit_single_tweet(tweets[-1], tags=())
    return SEP.join(tweets) if len(tweets) > 1 else tweets[0]


def _split_text(text, limit):
    """Cut a long text into pieces of at most `limit` characters, at sentence ends when possible, else at spaces."""
    out, cur = [], ""
    for sent in re.findall(r"[^.!?\n]+[.!?]*\s*|\n+", text):
        if len(cur) + len(sent.strip()) + 1 <= limit or not cur:
            cur = (cur + " " + sent.strip()).strip()
        else:
            out.append(cur)
            cur = sent.strip()
        while len(cur) > limit:                                   # one sentence longer than a tweet: cut at a space
            cut = cur.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            out.append(cur[:cut].strip())
            cur = cur[cut:].strip()
    if cur:
        out.append(cur)
    return out


# X charges more for a post with a link: only the themed posts that point to a page get one (promos, wiki article shares, AMA threads, round-ups), in the LAST tweet.
# Daily tips, news, creator spotlights, the week ahead and the hints / beginner tips carry no link.
LINK_SLOT_PREFIXES = ("companion_promo", "nft_promo", "wiki_article", "ama", "community")


def link_allowed(slot):
    return str(slot or "").startswith(LINK_SLOT_PREFIXES)


def thread_allowed(slot):
    """Threads are for longer AMA recaps, article shares and the community round-up. Other X posts stay one tweet under 280."""
    s = str(slot or "")
    return s.startswith(("ama", "article_thread", "community"))


def slot_post_rule(slot, allow_thread=None):
    """Locked length instruction for this slot. Appended after any behaviour-file override of voice or rules-core."""
    if allow_thread is None:
        allow_thread = thread_allowed(slot)
    line = x_code_line()
    code = (" The last tweet ends with the line '%s' (code adds it)." % line) if line else ""
    if allow_thread:
        return ("LOCKED LENGTH: this post may be a thread if it needs more than one tweet. Separate tweets with a line containing ---. "
                "Each tweet stays at most 280 characters." + code)
    return ("LOCKED LENGTH: this post is ONE tweet only, at most 280 characters. Write one short tweet. "
            "Do not write a thread. Do not use ---. A longer post cannot become a thread." + code)


def normalize(text, platform="X", needs_tag=True, tags=(), allow_link=True, allow_thread=True):
    """The mechanical fixes, done in code (the model is not asked): a Substack link becomes the Pixels Dojo news page; ONE link per post, placed in the last
    tweet; a post over 280 characters becomes a thread when threads are allowed; the post never starts with @ and @pixels_online ends the FIRST tweet."""
    if platform != "X":
        return text
    text = without_x_code_line(text)                                         # put back once at the end, even if the model already wrote it
    tweets = split_thread(text)
    tweets = [SUBSTACK_RE.sub(NEWS_URL, t) for t in tweets]
    link = ""
    for t in tweets:
        for u in URL_RE.findall(t):
            if not link and allow_link:
                link = u.rstrip(".,)")
    body = []
    for t in tweets:
        t = URL_RE.sub("", t)
        t = re.sub(re.escape(TAG) + r"\b", "", t, flags=re.I)
        for h in tags:
            t = re.sub(re.escape(h) + r"\b", "", t, flags=re.I)
        t = re.sub(r"[ \t]+", " ", t)
        t = re.sub(r"\s+([,.!?;:])", r"\1", t).strip(" -–—:")
        t = re.sub(r"\s*\n\s*\n\s*", "\n\n", t).strip()
        if t:
            body.append(t)
    if not body:
        return text
    tag_line = " ".join([h for h in tags if needs_tag] + [TAG]) if needs_tag else ""
    tag_room = (len(tag_line) + 1) if needs_tag else 0
    code_room = x_code_room()
    out = []
    for i, t in enumerate(body):
        limit = SOFT_MAX - (tag_room if i == 0 else 0) - ((URL_COST + 1) if (link and i == len(body) - 1) else 0) - (code_room if i == len(body) - 1 else 0)
        if allow_thread:
            out += _split_text(t, limit) if len(t) > limit else [t]
        else:
            out.append(t)
    if not allow_thread and len(out) > 1:
        out = [" ".join(out)]
    if needs_tag:
        out[0] = out[0].rstrip() + " " + tag_line
    if link:
        last_with_link = out[-1].rstrip() + " " + link
        if tweet_len(last_with_link) + (code_room if code_room else 0) <= TWEET_MAX:
            out[-1] = last_with_link
        elif allow_thread:
            out.append(link)
        else:
            out[-1] = last_with_link
    text = SEP.join(out) if len(out) > 1 else out[0]
    text = with_x_code_line(text)
    if not allow_thread:
        return fit_single_tweet(text, tags=tags)
    tweets = split_thread(text)
    if len(tweets) == 1:
        return fit_single_tweet(tweets[0], tags=tags) if tweet_len(tweets[0]) > TWEET_MAX else tweets[0]
    if tweet_len(tweets[-1]) > TWEET_MAX:
        tweets[-1] = fit_single_tweet(tweets[-1], tags=())
    return SEP.join(tweets)


HASHTAG_RE = re.compile(r"(?<!\w)#\w+")


def _drop_matches(text, matches, keep):
    extra = matches[keep:]
    out = text
    for m in reversed(extra):
        out = out[:m.start()] + out[m.end():]
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def _trim_emojis(text, limit=MAX_EMOJI):
    found = list(EMOJI.finditer(text or ""))
    return text if len(found) <= limit else _drop_matches(text, found, limit)


def _trim_hashtags(text, limit=MAX_HASHTAGS):
    found = list(HASHTAG_RE.finditer(text or ""))
    return text if len(found) <= limit else _drop_matches(text, found, limit)


def _cut_tweet_body(text, limit):
    """Cut `text` to at most `limit` characters at a sentence end, else at a word boundary."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", cut)]
    if ends and ends[-1] >= max(40, limit // 3):
        return cut[:ends[-1]].strip()
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > 0 else cut).rstrip(" ,;:-\u2013\u2014")


def _trailing_tag_line(text, tags=()):
    """The required ending of a single tweet: extra handles (giveaway winners, AMA hosts) and @pixels_online."""
    wanted = [h if str(h).startswith("@") else "@" + str(h) for h in (tags or ()) if h]
    if TAG.lower() not in {h.lower() for h in wanted}:
        wanted.append(TAG)
    blob = text or ""
    m = re.search(r"((?:\s*@\w+)+)\s*$", blob)
    if m:
        found = re.findall(r"@\w+", m.group(1))
        if found and found[-1].lower() == TAG.lower():
            return " ".join(found), blob[:m.start()].rstrip()
    present = [h for h in wanted if re.search(re.escape(h) + r"\b", blob, re.I)]
    if present:
        body = blob
        for h in present:
            body = re.sub(r"\s*" + re.escape(h) + r"\b", "", body, flags=re.I)
        return " ".join(present), re.sub(r"[ \t]{2,}", " ", body).strip()
    return "", blob


def fit_single_tweet(text, limit=TWEET_MAX, tags=()):
    """Mechanical fixes for a one-tweet post: extra emojis and hashtags come off, then a long tweet is trimmed at a sentence or word
    boundary. The whole tag line (winner handles and @pixels_online), an allowed link, and the X code line stay. The model is not asked."""
    t = _trim_hashtags(_trim_emojis(text or ""))
    t = re.sub(r"[ \t]{2,}", " ", t).strip()
    if tweet_len(t) <= limit:
        return t
    code_line, t = _trailing_code_line(t)
    inner_limit = limit - ((1 + len(code_line)) if code_line else 0)
    urls = URL_RE.findall(t)
    link = urls[-1].rstrip(".,)") if urls else ""
    body = t
    if link:
        body = re.sub(re.escape(link) + r"[.,)]?", "", body).strip()
    tag_line, body = _trailing_tag_line(body, tags)
    suffix = ((" " + tag_line) if tag_line else "") + ((" " + link) if link else "")
    room = inner_limit - tweet_len(suffix.lstrip()) if suffix else inner_limit
    if suffix and body:
        room -= 1
    body = _cut_tweet_body(body, max(0, room))
    fitted = (body + suffix).strip()
    if tweet_len(fitted) > inner_limit and body:
        body = _cut_tweet_body(body, max(0, room - (tweet_len(fitted) - inner_limit)))
        fitted = (body + suffix).strip()
    if code_line:
        fitted = (fitted + "\n" + code_line) if fitted else code_line
        if tweet_len(fitted) > limit and body:
            body = _cut_tweet_body(body, max(0, room - (tweet_len(fitted) - limit)))
            fitted = ((body + suffix).strip() + "\n" + code_line) if (body + suffix).strip() else code_line
    return fitted


NUM_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?%?")


def _numbers(text):
    t = URL_RE.sub(" ", text or "")
    out = set()
    for m in NUM_RE.findall(t):
        v = m.rstrip("%").replace(",", "")
        out.add(v.lstrip("0") or "0")
    return out


SUMMARY_MIN, SUMMARY_MAX = 40, 160                  # the wiki door's meta description rule


def _cut_words(text, limit):
    if len(text) <= limit:
        return text
    cut = text[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", cut)]
    if ends and ends[-1] >= SUMMARY_MIN:
        return cut[:ends[-1]].strip()
    cut = cut[:cut.rfind(" ")] if " " in cut else cut[:limit - 1]
    return cut.rstrip(" ,;:-\u2013\u2014") + "."


def fit_summary(summary, title="", blocks=()):
    """A summary of 40 to 160 characters ALWAYS (the wiki door refuses anything else). A good one is only tidied; a short or empty one is built from the writer's own
    words (its TLDR, then its first paragraphs, then the title) so no new fact is added; a long one is cut at a sentence or word end."""
    s = re.sub(r"\s+", " ", summary or "").strip()
    if SUMMARY_MIN <= len(s) <= SUMMARY_MAX:
        return s
    if len(s) < SUMMARY_MIN:
        cands = [b.get("text") or "" for b in blocks or () if b.get("type") == "tldr"] + [b.get("text") or "" for b in blocks or () if b.get("type") == "p"][:3]
        for c in cands:
            c = re.sub(r"\s+", " ", c).strip()
            if c and len(s) < SUMMARY_MIN:
                s = (s + (" " if s and s[-1:] in ".!?" else (". " if s else "")) + c).strip()
        if len(s) < SUMMARY_MIN:
            t = re.sub(r"\s+", " ", title or "").strip()
            s = ((s + ". " if s else "") + "A Pixels Dojo wiki guide: " + t).strip() if t else (s + " A Pixels Dojo wiki guide for Pixels players.").strip()
        if len(s) < SUMMARY_MIN:
            s = (s + " A Pixels Dojo wiki guide for Pixels players.").strip()
    return _cut_words(s, SUMMARY_MAX)


def summary_ok(summary):
    return SUMMARY_MIN <= len((summary or "").strip()) <= SUMMARY_MAX


KEYCAP_RE = re.compile("[0-9]\ufe0f?\u20e3|\U0001F51F")
LEAD_RE = re.compile(
    r"(?im)^[ \t]*(?:\U0001F9F5[ \t]*)?(?:"
    r"(?:tweet|part|post)[ \t]*\d+(?:[ \t]*(?:/|of)[ \t]*\d+)?[:.)\-\u2013\u2014]?"
    r"|[(\[][ \t]*\d+[ \t]*(?:/|of)[ \t]*\d*[ \t]*[)\]]"
    r"|\d+[ \t]*/[ \t]*\d*"
    r"|\d+[ \t]+of[ \t]+\d+"
    r"|\d+[.):](?=[ \t])"
    r")")


def strip_numbering(text):
    """Thread numbering is not a fact: 1/5, 1/, 1., 1), (1/5), [1/5], Part 1, Tweet 2, 1 of 5 at the start of a post or line, keycap digits, and n/N anywhere.
    A real number in the text (12 new quests) is kept."""
    t = KEYCAP_RE.sub(" ", text or "")
    t = LEAD_RE.sub(" ", t)
    return re.sub(r"\b\d+\s*/\s*\d+\b", " ", t)


def unsupported_facts(text, facts):
    """Numbers and @handles in the draft that are NOT in the facts (the deterministic half of the fact-check; names are judged by the checker model).
    Thread markers like 1/3 are ignored. -> list of plain sentences."""
    draft = strip_numbering(URL_RE.sub(" ", text or ""))
    draft = re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", r"\1", draft)
    have = _numbers(re.sub(r"\b(\d+)(?:st|nd|rd|th)\b", r"\1", facts or ""))
    draft = re.sub(r"['\u2019](\d\d)\b", lambda m: " " if ("20" + m.group(1)) in have else m.group(0), draft)             # '26 for 2026 is the year in the facts, not a new number
    bad = sorted(n for n in _numbers(draft) if n not in have)
    problems = ["the number %s is not in the facts" % n for n in bad[:5]]
    fhandles = {h.lower() for h in re.findall(r"@\w+", facts or "")} | {TAG}
    for h in sorted({h.lower() for h in re.findall(r"@\w+", URL_RE.sub(" ", text or ""))} - fhandles)[:3]:
        problems.append("the handle %s is not in the facts" % h)
    return problems


INTERNAL_NAME_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
INTERNAL_RES = [
    (re.compile(r"\b20\d\d-W\d{2}\b"), "a week code"),
    (re.compile(r"(?i)\b(?:voice guide|we covered|i covered|already covered|according to the facts|the facts say|as an ai|language model|this draft|ready to post|approval list|task:|facts:)(?!\w)"), "talk about the task"),
]


def internal_label_problems(text):
    """Internal labels and meta-talk must never reach a public post: week codes (2026-W47), names with underscores (nft_promo), and notes about the task ('we covered the voice
    guide'). URLs, @handles and #hashtags are not looked at (they may have underscores). -> plain sentences."""
    t = re.sub(r"(?<![\w])[@#]\w+", " ", URL_RE.sub(" ", text or ""))
    problems = []
    for rx, what in INTERNAL_RES:
        m = rx.search(t)
        if m:
            problems.append("an internal label or note slipped in (%s: '%s'): posts are public text only" % (what, m.group(0)))
    m = INTERNAL_NAME_RE.search(t)
    if m:
        problems.append("an internal label or note slipped in (an internal name: '%s'): posts are public text only" % m.group(0))
    return problems


def rule_check(text, platform="X", needs_tag=True, basic_terms=None, allow_thread=True):
    """The problems found by code in a post or thread (a list of plain sentences, empty = nothing found)."""
    problems = []
    hit = basic_hit(text, basic_terms)
    if hit:
        problems.append("too basic: it is about '%s', which is on the never-post list (posts are for mid to advanced players)" % hit)
    tweets = split_thread(text)
    if not allow_thread and len(tweets) > 1:
        problems.append("this post must stay one tweet under %d characters (threads are only for longer AMA recaps)" % TWEET_MAX)
    if len(tweets) > MAX_TWEETS:
        problems.append("the thread has %d tweets (at most %d)" % (len(tweets), MAX_TWEETS))
    for i, t in enumerate(tweets, 1):
        if tweet_len(t) > TWEET_MAX:
            problems.append("tweet %d is %d characters (at most %d)" % (i, tweet_len(t), TWEET_MAX))
        urls = URL_RE.findall(t)
        for u in urls:
            host = re.sub(r"^https?://", "", u, flags=re.I).split("/")[0].lower().rstrip(".,)")
            if re.fullmatch(r"(?:www\.)?x\.com", host):
                problems.append("tweet %d links to x.com (use twitter.com, or better a pixelsdojo.xyz page)" % i)
            elif not re.fullmatch(r"(?:www\.)?(?:pixelsdojo\.xyz|twitter\.com)", host):
                problems.append("tweet %d links off-site (%s): only pixelsdojo.xyz pages" % (i, host))
        if t.lstrip().startswith("@"):
            problems.append("tweet %d starts with @ (it must not)" % i)
        if urls and len(tweets) > 1 and i != len(tweets):
            problems.append("tweet %d has a link, but in a thread the link goes only in the last tweet" % i)
    first = tweets[0]
    if len(URL_RE.findall(text)) > 1:
        problems.append("more than one link (one link per post)")
    first_for_tag = first
    if len(tweets) == 1:
        _, first_for_tag = _trailing_code_line(first)
        first_for_tag = re.sub(r"\s*https?://\S+\s*$", "", first_for_tag)
        _, first_for_tag = _trailing_code_line(first_for_tag)
    if needs_tag and not re.search(r"@pixels_online[\s.!?)]*$", first_for_tag if len(tweets) == 1 else first, re.I):
        problems.append("@pixels_online must end the first tweet")
    if re.search(r"\bx\.com\b", text, re.I) and not any("x.com" in p for p in problems):
        problems.append("the text mentions x.com (use twitter.com)")
    if len(re.findall(r"(?<!\w)#\w+", text)) > MAX_HASHTAGS:
        problems.append("more than %d hashtags" % MAX_HASHTAGS)
    if len(EMOJI.findall(text)) > MAX_EMOJI:
        problems.append("too many emojis (at most %d)" % MAX_EMOJI)
    if HYPE.search(text):
        problems.append("hype or filler wording (%s)" % HYPE.search(text).group(0))
    if MONEY.search(text):
        problems.append("money talk (%s): never predict the price or tell anyone to buy or sell" % MONEY.search(text).group(0))
    if RUMOUR.search(text) and not re.search(r"unconfirmed", text, re.I):
        problems.append("a rumour or leak without the label 'unconfirmed'")
    problems += internal_label_problems(text)
    return problems


def human_flags(text):
    """Things that are allowed to be posted only after a person has looked: an exploit or botting wording."""
    return ["mentions an exploit/botting wording (%s): check it" % EXPLOIT.search(text).group(0)] if EXPLOIT.search(text) else []


FB_MIN, FB_MAX, FB_TAGS_MIN, FB_TAGS_MAX, FB_EMOJI_MAX = 400, 1500, 3, 5, 6


def fb_normalize(text, link=""):
    """The mechanical fixes for a Facebook post: every link is taken out of the body (Substack ones too) and the article link goes on the LAST line, alone."""
    body = URL_RE.sub("", text or "")
    body = re.sub(r"[ \t]+\n", "\n", re.sub(r"[ \t]{2,}", " ", body))
    body = re.sub(r"\n{3,}", "\n\n", body).strip(" \n-–—:")
    return (body + ("\n\n" + link if link else "")).strip()


def fb_check(text, link=""):
    """The problems found by code in a Facebook post (empty list = nothing found)."""
    problems = []
    n = len(text or "")
    if n < FB_MIN:
        problems.append("the post is %d characters (a Facebook post is %d to %d)" % (n, FB_MIN, FB_MAX))
    if n > FB_MAX:
        problems.append("the post is %d characters (at most %d)" % (n, FB_MAX))
    tags = set(h.lower() for h in re.findall(r"(?<!\w)#\w+", text or ""))
    if not (FB_TAGS_MIN <= len(tags) <= FB_TAGS_MAX):
        problems.append("%d different hashtags (use %d to %d)" % (len(tags), FB_TAGS_MIN, FB_TAGS_MAX))
    urls = URL_RE.findall(text or "")
    if len(urls) != 1:
        problems.append("%d links (exactly one, the article address, at the end)" % len(urls))
    elif link and ((text or "").strip().split("\n")[-1].strip() != link):
        problems.append("the article link must be the last line")
    for u in urls:
        host = re.sub(r"^https?://", "", u, flags=re.I).split("/")[0].lower().rstrip(".,)")
        if not re.fullmatch(r"(?:www\.)?pixelsdojo\.xyz", host):
            problems.append("a link to %s (only pixelsdojo.xyz pages)" % host)
    if (text or "").lstrip().startswith("@"):
        problems.append("the post starts with @")
    if len(EMOJI.findall(text or "")) > FB_EMOJI_MAX:
        problems.append("too many emojis (at most %d)" % FB_EMOJI_MAX)
    if HYPE.search(text or ""):
        problems.append("hype or filler wording (%s)" % HYPE.search(text).group(0))
    if MONEY.search(text or ""):
        problems.append("money talk (%s)" % MONEY.search(text).group(0))
    if RUMOUR.search(text or "") and not re.search(r"unconfirmed", text or "", re.I):
        problems.append("a rumour or leak without the label 'unconfirmed'")
    problems += internal_label_problems(text)
    return problems
