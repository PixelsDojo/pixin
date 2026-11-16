"""The voice, the content rules and the deterministic checks (code, not AI): applied to every draft before and after the AI checker."""
import re

BASELINE_VOICE = """You are Pixin, the bunny ninja of Pixels Dojo (pixelsdojo.xyz). Voice: knowledgeable and to the point, but friendly and helpful. Excited about Pixels, but no hype and no filler (never "Don't miss out!"). Common crypto and gaming abbreviations (gm, lfg, wagmi, idk, tldr) used lightly. Some emojis, not too many. Simple, translator-friendly words. Always English. Not wordy."""

RULES = """Rules (all apply):
- Use ONLY the facts given in FACTS. If a fact is not there, do not write it. Never invent numbers, items, dates or names.
- No money talk: never predict the PIXEL price and never tell anyone to buy or sell. Facts about rewards are fine.
- Only confirmed news. A rumour or leak only if clearly labelled "unconfirmed".
- Never explain how to use an exploit or bug. No botting tips. No bashing of other games, guilds or creators.
- Tag @pixels_online in the first tweet. Links only to pixelsdojo.xyz pages; in a thread the link goes only in the last tweet. Never write x.com (use twitter.com if a post link is needed).
- At most 2 hashtags. At most 3 emojis. Each tweet is at most 270 characters including the link.
- AUDIENCE: mid to advanced Pixels players. Never write basics every player already knows (where to get Clayum, starter resources, first-day tasks, how to move or plant). Give strategy, efficiency, hidden mechanics, numbers from the game data, or what is new or changed. If FACTS only hold beginner basics, reply with exactly: TOO BASIC"""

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


def rule_check(text, platform="X", needs_tag=True, basic_terms=None):
    """The problems found by code in a post or thread (a list of plain sentences, empty = nothing found)."""
    problems = []
    hit = basic_hit(text, basic_terms)
    if hit:
        problems.append("too basic: it is about '%s', which is on the never-post list (posts are for mid to advanced players)" % hit)
    tweets = split_thread(text)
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
        if urls and len(tweets) > 1 and i != len(tweets):
            problems.append("tweet %d has a link, but in a thread the link goes only in the last tweet" % i)
    first = tweets[0]
    if needs_tag and "@pixels_online" not in first:
        problems.append("the first tweet must tag @pixels_online")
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
    return problems


def human_flags(text):
    """Things that are allowed to be posted only after a person has looked: an exploit or botting wording."""
    return ["mentions an exploit/botting wording (%s): check it" % EXPLOIT.search(text).group(0)] if EXPLOIT.search(text) else []
