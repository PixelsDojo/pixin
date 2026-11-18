"""The weekly content calendar (confirmed by the owner): about 2 posts a day, 7 days a week: one daily Pixels post (tip or news) plus one
themed slot. Extras (AMA thread, news, events, the monthly giveaway reminder) come ON TOP and never replace a slot."""
import datetime
import os

try:
    from zoneinfo import ZoneInfo
    SAST = ZoneInfo("Africa/Johannesburg")
except Exception:                                   # no timezone database in this image: SAST is a fixed +2 hours, no daylight saving
    SAST = datetime.timezone(datetime.timedelta(hours=2), "SAST")

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# themed slot per weekday: (slot name, what it is, the on-site page it links to when it is a promo)
THEMED = {
    0: ("companion_promo", "Companion promo (weekly)", "https://www.pixelsdojo.xyz/companion"),
    1: ("wiki_article_1", "Wiki article #1 + social share", None),
    2: ("creator_spotlight", "Creator spotlight: the best creator post of the week, added to Dojo Picks + shared", None),
    3: ("nft_promo", "NFT printing promo (weekly)", "https://www.pixelsdojo.xyz/merch"),
    4: ("wiki_article_2", "Wiki article #2 + social share", None),
    5: ("hints_or_board", "Hints and tips (recycled wiki) or community board requests round-up", None),
    6: ("week_ahead", "Week ahead: upcoming events + what's new", None),
}


def now_sast(now=None):
    return (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(SAST)


def day_str(d):
    return d.strftime("%Y-%m-%d")


BEGINNER_EVERY_WEEKS = int(os.environ.get("PIXIN_BEGINNER_TIP_EVERY_WEEKS", "2") or 2)         # 1 = every Saturday, 2 = every other Saturday


def beginner_week(date):
    """Is this Saturday a beginner-tip Saturday? (every BEGINNER_EVERY_WEEKS weeks, by ISO week number)"""
    return date.weekday() == 5 and date.isocalendar()[1] % max(1, BEGINNER_EVERY_WEEKS) == 0


def slots_for(date):
    """The two regular slots of a day. date: a datetime.date or a 'YYYY-MM-DD' string. On a beginner-tip Saturday the themed slot is the Beginner tip
    (instead of the hints / community board round-up); everything else is for mid to advanced players."""
    if isinstance(date, str):
        date = datetime.date.fromisoformat(date)
    wd = date.weekday()
    name, label, link = THEMED[wd]
    if beginner_week(date):
        name, label, link = "beginner_tip", "Beginner tip (for players who are new; instead of the hints round-up)", None
    return [
        {"slot": "daily", "label": "Daily Pixels post (tip or news)", "link": None, "weekday": DAYS[wd]},
        {"slot": name, "label": label, "link": link, "weekday": DAYS[wd]},
    ]


def pretty(date):
    if isinstance(date, str):
        date = datetime.date.fromisoformat(date)
    return "%s %d %s" % (DAYS[date.weekday()], date.day, date.strftime("%b"))
