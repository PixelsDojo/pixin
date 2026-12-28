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
              "question": "Question for you", "thread": "X thread", "giveaway": "Giveaway reminder", "dropped": "Skipped",
              "mention_reply": "Reply to an X mention"}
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
    (r"retry limit is reached|will not be tried again automatically", "I tried this on several nights and will not try it again by myself. Type ama redo if you want another try."),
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


# a flag on an item (as the code wrote it) -> ("doubt" | "note", one plain sentence). A doubt is something she should look at; a note is only information.
_FLAGS = [
    (r"approving this also saves the wiki recap DRAFT", "note", "If you approve it, I also save the wiki recap as a draft. Nobody can see it until you publish it."),
    (r"the wiki recap was NOT made", "doubt", "Only the X thread was made, the wiki draft could not be made. Type run wiki to try the wiki draft again."),
    (r"is named in the AMA but .* handle is not known", "doubt", None),                                    # filled in by plain_flag (needs the name)
    (r"the transcript was very long", "doubt", "The transcript was very long, so I only read the first part of it."),
    (r"part\(s\) of the transcript could not be read", "doubt", "Some parts of the transcript could not be read tonight, so the recap may miss things."),
    (r"example posts pasted by the owner", "note", "It also learned from the posts you pasted."),
    (r"no 'moved' wording", "note", "This is the first round-up, so it does not say what moved."),
    (r"exploit/botting", "doubt", "It mentions something that sounds like an exploit or botting. Please check it."),
    (r"numbers from your text that are not in the article", "doubt", "Some numbers from your text are missing in the article. Please check them."),
    (r"is not in the facts|fact-checker|checker:|checker said|NOT checked", "doubt", "My second reader was not sure about it."),
    (r"daily cap|hub", "note", "The community hub's daily limit was reached while I was reading it, so I may have missed a view."),
]


def plain_flag(raw, number=None):
    """-> ("doubt" or "note", a plain sentence) for one flag. Unknown flags are a doubt with a safe generic sentence (the raw text stays in 'show N')."""
    import re as _re
    text = str(raw or "")
    for pat, kind, sentence in _FLAGS:
        if _re.search(pat, text, _re.I):
            if sentence is None:
                m = _re.match(r"^\s*(\S+) is named in the AMA", text)
                name = m.group(1) if m else "A host"
                return kind, "I do not know %s's X name, so I did not tag them. To add it, type: handle %s @name" % (name, name.lower())
            return kind, sentence
    return "doubt", "Something about it needs a closer look."


def plain_flags(flags, number=None):
    """-> ([doubt sentences], [note sentences]), each sentence once."""
    doubts, notes = [], []
    for f in flags or []:
        kind, s = plain_flag(f, number)
        bucket = doubts if kind == "doubt" else notes
        if s not in bucket:
            bucket.append(s)
    return doubts, notes


def dropped_line(topic, raw, retry=False):
    """The one-line note for a draft that did not make it. No action is needed, and it says so. retry=True: the work is kept and tried again tomorrow night."""
    if retry:
        return "I could not finish \"%s\" tonight. %s I kept everything and will try again tomorrow night. You do not need to do anything." % (preview(topic, 60), plain_reason(raw, "Something went wrong on my side."))
    return "I skipped \"%s\". %s You do not need to do anything." % (preview(topic, 60), plain_reason(raw))

