"""How Pixin talks to the owner (docs/p3-spec.md, "How Pixin talks to Lizzy"). One place for the greeting, the plain labels and the plain reasons, so every message
sounds the same: easy to read, everyday words, short sentences, no internal terms. The technical reason is kept in the item (payload) and the logs and is shown only
by "show N" / "show dropped". Standard library only."""
import datetime
import re

OWNER = "Lizzy"
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _date(day):
    if isinstance(day, datetime.datetime):
        return day.date()
    if isinstance(day, datetime.date):
        return day
    return datetime.date.fromisoformat(str(day)[:10])


def weekday_date(day):
    """'Monday 23 Nov'"""
    d = _date(day)
    return "%s %d %s" % (WEEKDAYS[d.weekday()], d.day, MONTHS[d.month - 1])


def greeting(day):
    """'Hi Lizzy, it is Monday 23 Nov.'"""
    return "Hi %s, it is %s." % (OWNER, weekday_date(day))


def plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))


# what an item is, in everyday words (used in the daily list)
KIND_WORDS = {"post": "X post", "news": "News post", "wiki_article": "Wiki article and share posts", "alert": "Heads-up", "voice_guide": "Writing style notes",
              "question": "Question for you", "thread": "X thread", "giveaway": "Giveaway reminder", "dropped": "Skipped"}
STATUS_WORDS = {"pending": "still waiting for your answer", "approved": "already approved", "rejected": "already rejected", "answered": "already answered",
                "dropped": "skipped", "posted": "already posted"}


def preview(text, n=60):
    """The first line of a draft, short, for a one-line list entry."""
    t = re.sub(r"\s+", " ", re.sub(r"\n\s*---+\s*\n", " ", text or "")).strip()
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


# the technical reason (as the code wrote it) -> one plain sentence. Order matters: the first match wins.
_REASONS = [
    (r"community hub|too few usable|hub could not", "I could not get enough from the community hub, so I wrote my normal Saturday post instead."),
    (r"too basic|beginner", "It was too basic for your readers."),
    (r"no other provider|could not be read|fact-checker's answer|could not fact-check", "My second reader was not available, so I could not double-check it."),
    (r"is not in the facts|fact-checker|did not match|not in the source", "Something in it did not match what I had read, so I did not trust it."),
    (r"thread must have|too long|characters|over 280|tweet", "It did not fit the post rules (too long or too short)."),
    (r"price|buy|sell|advice", "It sounded like money advice, which I never write."),
    (r"link", "A link in it was not allowed."),
    (r"model|provider|timeout|timed out|unavailable|rate", "My writing helpers were busy or offline."),
]


def plain_reason(raw, default="It did not pass my checks."):
    """One plain sentence for a raw reason. Unknown reasons get a safe generic sentence (the raw text stays in the item for 'show dropped' and the logs)."""
    low = str(raw or "").lower()
    for pat, sentence in _REASONS:
        if re.search(pat, low):
            return sentence
    return default


def dropped_line(topic, raw, retry=False):
    """The one-line note for a draft that did not make it. No action is needed, and it says so. retry=True: the work is kept and tried again tomorrow night."""
    if retry:
        return "I could not finish \"%s\" tonight. %s I kept everything and will try again tomorrow night. You do not need to do anything." % (preview(topic, 60), plain_reason(raw, "Something went wrong on my side."))
    return "I skipped \"%s\". %s You do not need to do anything." % (preview(topic, 60), plain_reason(raw))

