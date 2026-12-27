"""One-off catch-up of recent Pixels Post issues that were marked seen before X posting was on.

Reads the last N issues (default 4), splits multi-topic newsletters, and writes fresh X + wiki drafts
for topics that were never posted or published. Already posted or published topics are skipped.
"""
import re

from . import approvals, calendar, news_topics, words

DEFAULT_N = 4
MAX_N = 8
GENERIC_TITLES = {
    "shop", "store", "events", "event", "hud", "quests", "quest", "pets", "pet",
    "guilds", "guild", "land rentals", "land rental", "topic", "news", "wiki",
    "wiki article", "pixels post",
}


def parse_n(text, default=DEFAULT_N):
    raw = str(text or "").strip()
    if not raw:
        return default
    try:
        n = int(raw.split()[0])
    except (TypeError, ValueError):
        return default
    return max(1, min(MAX_N, n))


def recent_issues(feed, n=DEFAULT_N):
    items = list(feed or [])
    return items[:max(1, min(MAX_N, int(n or DEFAULT_N)))]


def pending_topics(store, feed, n=DEFAULT_N):
    """Topics from the last N issues that still need a draft."""
    out = []
    for issue in recent_issues(feed, n):
        if issue.get("is_ama") or news_topics.split_topics(issue)[0].get("is_ama"):
            continue
        for topic in news_topics.split_topics(issue):
            if news_topics.topic_handled(store, topic):
                continue
            out.append(topic)
    return out


def _clean_title(text):
    title = re.sub(r"\s+", " ", str(text or "")).strip(" \t-–—:.")
    title = re.sub(r"(?i)^wiki:\s*", "", title).strip()
    return title


def _generic(title):
    cleaned = _clean_title(title).lower()
    return (not cleaned) or cleaned in GENERIC_TITLES


def _first_line(text):
    for line in str(text or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line
    return ""


def _first_sentence(text):
    blob = re.sub(r"\s+", " ", str(text or "")).strip()
    if not blob:
        return ""
    return re.split(r"(?<=[.!?])\s+", blob)[0].strip(" .")


def headline(item):
    """Real topic/headline for a draft. Falls back to the category only when no title exists."""
    item = item or {}
    payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
    article = payload.get("article") if isinstance(payload.get("article"), dict) else {}
    facts = payload.get("facts") or ""
    fact_body = ""
    if facts:
        parts = str(facts).split("\n", 2)
        fact_body = parts[2] if len(parts) >= 3 else facts
    candidates = [
        article.get("title"),
        _first_line(item.get("text")) if item.get("kind") == "wiki_article" else "",
        item.get("topic"),
        _first_sentence(fact_body),
        _first_sentence(item.get("text")),
        _first_line(item.get("text")),
    ]
    for raw in candidates:
        title = _clean_title(raw)
        if title and not _generic(title) and not title.lower().startswith("from the pixels post"):
            return title[:70]
    return approvals.label(item) if item.get("kind") else "Draft"


def kind_word(item):
    kind = (item or {}).get("kind")
    if kind == "news":
        return "News"
    if kind == "wiki_article":
        return "Wiki"
    return approvals.label(item or {})


def summary_line(item):
    """'19. News — New Shop Bundles' for the catch-up summary and draft cards."""
    n = (item or {}).get("number") or "?"
    return "%s. %s — %s" % (n, kind_word(item), headline(item))


def card_text(item):
    """One draft card: numbered headline, then a short preview of the draft."""
    preview = words.preview((item or {}).get("text") or "", 180)
    line = summary_line(item)
    return line + (("\n" + preview) if preview else "")


def run(engine, n=DEFAULT_N, day=None):
    """Make catch-up drafts and number them on today's list. -> a plain reply for Telegram."""
    day = day or engine.store.get("list_day") or calendar.day_str(calendar.now_sast())
    engine.prepare(day)
    engine.store.put("list_day", day)
    engine.last_catchup_ids = []
    topics = pending_topics(engine.store, engine.feed, n)
    if not topics:
        return "Nothing new to catch up. The last %d Pixels Post issues are already drafted, posted or published." % n
    made = []
    for topic in topics:
        ids = engine.draft_news_topic(day, topic, slot_prefix="catchup")
        made.extend(ids)
    if not made:
        return "I read the last %d Pixels Post issues and could not make a new draft this time. Try catchup again in a few minutes." % n
    numbers = engine.store.append_numbers(day, made)
    engine.write_ready()
    engine.last_catchup_ids = list(made)
    lines = ["Catch-up from the last %d Pixels Post issues: %d new draft%s." % (n, len(made), "" if len(made) == 1 else "s")]
    for iid in made:
        it = engine.store.item(iid)
        it["number"] = numbers[iid]
        lines.append(summary_line(it))
    return "\n".join(lines)
