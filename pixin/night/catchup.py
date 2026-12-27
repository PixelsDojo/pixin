"""One-off catch-up of recent Pixels Post issues that were marked seen before X posting was on.

Reads the last N issues (default 4), splits multi-topic newsletters, and writes fresh X + wiki drafts
for topics that were never posted or published. Already posted or published topics are skipped.
"""
from . import calendar, news_topics

DEFAULT_N = 4
MAX_N = 8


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


def run(engine, n=DEFAULT_N, day=None):
    """Make catch-up drafts and number them on today's list. -> a plain reply for Telegram."""
    day = day or engine.store.get("list_day") or calendar.day_str(calendar.now_sast())
    engine.prepare(day)
    engine.store.put("list_day", day)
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
    lines = ["Catch-up from the last %d Pixels Post issues: %d new draft%s." % (n, len(made), "" if len(made) == 1 else "s")]
    for iid in made:
        it = engine.store.item(iid)
        it["number"] = numbers[iid]
        lines.append("%d. %s - %s" % (it["number"], it["kind"].replace("_", " "), (it["topic"] or "")[:70]))
    lines.append("Tap Read to see a draft in full, then Yes, No or Edit.")
    return "\n".join(lines)
